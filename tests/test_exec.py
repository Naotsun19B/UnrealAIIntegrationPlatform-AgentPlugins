# Copyright 2026 Naotsun. Licensed under the MIT License.

"""Unit tests for exec.py.

Covers, section by section: argument-mode combinations (table-driven), the
project-root "exactly one .uproject" rule (shared with launch_editor.py via
uaip_project_root), the request-file input rules (alternate
data streams, credential/secret file identity comparison, junctions, hard
links), the request-body size boundary, port selection and the instance-proof
verification it is built on (including every per-failure guidance message),
credential attachment, the wall-clock Deadline and the bounded-read primitives
it drives (including the CPython-internal socket-timeout shrink), response
classification for every exit-code table row (0-6, commands and scenarios
alike), artifact URL/target extraction, save-name normalisation and
collision handling, temporary-file cleanup, the token/raw-folder separation
for text artifacts, and main()'s own wiring.

No sockets are used except where the exchange being tested - a peer that
never finishes answering, or the CPython-internal attribute chain the
deadline's socket-timeout shrink depends on - cannot be reproduced any other
way; those tests bind to 127.0.0.1 on an ephemeral port and never touch a
real editor or a real Saved/UAIP tree (every project used here lives under
tmp_path). Everywhere else, uaip_paths.verify_instance_proof() and the
lower-level send/fetch functions are monkeypatched to canned doubles, which
keeps the suite in the "seconds, not minutes" budget the pre-commit hook
needs.
"""

from __future__ import annotations

import argparse
import http.server
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from unittest.mock import Mock

import pytest

import exec as exec_module
import uaip_launch_record
import uaip_paths
import uaip_validation

# 32 lowercase hex characters - the exact shape uaip_paths.TOKEN_PATTERN
# requires, and the exact shape confirm_credential() will attach as
# "Bearer <...>".
VALID_TOKEN = "0123456789abcdef0123456789abcdef"


# ---------------------------------------------------------------------------
# Shared fixtures and helpers.
# ---------------------------------------------------------------------------


def _make_project(tmp_path: Path) -> Path:
    """Build a minimal but complete project root: one .uproject and an
    already-created Saved/UAIP/Requests folder, the precondition
    validate_request_file() checks before anything else."""
    project_root = tmp_path / "project"
    (project_root / "Saved" / "UAIP" / "Requests").mkdir(parents=True)
    (project_root / "Game.uproject").write_text("{}", encoding="utf-8")
    return project_root


def _write_request_file(project_root: Path, name: str, content: str = "{}") -> Path:
    path = project_root / "Saved" / "UAIP" / "Requests" / name
    path.write_text(content, encoding="utf-8")
    return path


def _write_token(project_root: Path, filename: str, content: str) -> None:
    uaip_dir = uaip_paths.uaip_dir(project_root)
    uaip_dir.mkdir(parents=True, exist_ok=True)
    (uaip_dir / filename).write_text(content, encoding="utf-8")


class _FakeStdin:
    """Stand-in for sys.stdin exposing only the .buffer attribute
    read_stdin_object() uses. Replacing sys.stdin wholesale (rather than
    trying to overwrite the real TextIOWrapper's .buffer in place) is what
    keeps this portable across the versions this tool set supports."""

    def __init__(self, data: bytes) -> None:
        self.buffer = io.BytesIO(data)


def _outcome(**overrides) -> exec_module.ResponseOutcome:
    defaults = dict(
        status=200,
        result={},
        interpretable=True,
        client_timed_out=False,
        connection_refused=False,
        body_over_limit=False,
        raw_body=b"",
    )
    defaults.update(overrides)
    return exec_module.ResponseOutcome(**defaults)


def _command_prepared(command: str = "UAIP.Core.HealthCheck", params: dict | None = None) -> exec_module.PreparedRequest:
    envelope = {exec_module.REQUEST_KEY_COMMAND: command, exec_module.REQUEST_KEY_PARAMS: params or {}}
    return exec_module.PreparedRequest(
        path=exec_module.PATH_COMMANDS,
        body=json.dumps(envelope).encode("utf-8"),
        timeout=exec_module.COMMAND_TIMEOUT_SECONDS,
        success_key=exec_module.RESPONSE_KEY_SUCCESS,
        payload=envelope,
    )


def _scenario_prepared(step_count: int | None) -> exec_module.PreparedRequest:
    steps: object = [{"Command": "X"} for _ in range(step_count)] if step_count is not None else "not-a-list"
    payload = {exec_module.SCENARIO_KEY_STEPS: steps}
    return exec_module.PreparedRequest(
        path=exec_module.PATH_SCENARIOS,
        body=json.dumps(payload).encode("utf-8"),
        timeout=exec_module.SCENARIO_TIMEOUT_SECONDS,
        success_key=exec_module.RESPONSE_KEY_ALL_STEPS_SUCCEEDED,
        payload=payload,
    )


def _proof_ok(
    mode: str = uaip_paths.INSTANCE_PROOF_MODE_FULL_HTTP, auth_required: bool = True
) -> uaip_paths.InstanceProofResult:
    return uaip_paths.InstanceProofResult(ok=True, failure=None, mode=mode, auth_required=auth_required, detail="ok")


def _proof_fail(
    failure: uaip_paths.InstanceProofFailure, detail: str = "failed"
) -> uaip_paths.InstanceProofResult:
    return uaip_paths.InstanceProofResult(ok=False, failure=failure, mode=None, auth_required=None, detail=detail)


def _payload_of_exact_size(target_bytes: int) -> dict:
    """Build a {"Command", "Params"}-shaped payload whose json.dumps() output
    is exactly `target_bytes` of UTF-8, for pinning encode_body()'s boundary."""
    payload = {"Command": "X", "Params": {"pad": ""}}
    base_len = len(json.dumps(payload).encode("utf-8"))
    assert target_bytes >= base_len
    payload["Params"]["pad"] = "a" * (target_bytes - base_len)
    assert len(json.dumps(payload).encode("utf-8")) == target_bytes
    return payload


def _make_part_file(directory: Path, content: bytes = b"data") -> Path:
    descriptor, name = tempfile.mkstemp(dir=directory)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(content)
    return Path(name)


# ---------------------------------------------------------------------------
# Junction / hard-link capability probes (probe the actual
# capability rather than infer it from os.name, and skip visibly).
# ---------------------------------------------------------------------------


def _create_junction(link_path: Path, target_path: Path) -> None:
    subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link_path), str(target_path)],
        check=True,
        capture_output=True,
        text=True,
    )


def _probe_junction_support() -> bool:
    with tempfile.TemporaryDirectory() as probe_dir:
        probe_path = Path(probe_dir)
        target_dir = probe_path / "target"
        target_dir.mkdir()
        link_dir = probe_path / "link"
        try:
            _create_junction(link_dir, target_dir)
        except (OSError, subprocess.CalledProcessError):
            return False
        finally:
            if link_dir.exists():
                try:
                    os.rmdir(link_dir)
                except OSError:
                    pass
        return True


def _probe_hardlink_support() -> bool:
    with tempfile.TemporaryDirectory() as probe_dir:
        probe_path = Path(probe_dir)
        target = probe_path / "target.txt"
        target.write_text("probe", encoding="utf-8")
        link = probe_path / "link.txt"
        try:
            os.link(target, link)
        except OSError:
            return False
        return True


_JUNCTIONS_SUPPORTED = _probe_junction_support()
_HARDLINKS_SUPPORTED = _probe_hardlink_support()

requires_junctions = pytest.mark.skipif(
    not _JUNCTIONS_SUPPORTED,
    reason="this environment cannot create an NTFS junction via mklink /J (probed directly)",
)
requires_hardlinks = pytest.mark.skipif(
    not _HARDLINKS_SUPPORTED,
    reason="this filesystem or user cannot create a hard link (probed directly)",
)


# ---------------------------------------------------------------------------
# parse_arguments(): every mode/argument combination, in command mode
# and in scenario mode.
# ---------------------------------------------------------------------------


_MODE_TABLE = [
    pytest.param(["UAIP.Core.HealthCheck"], True, "command", id="command_only"),
    pytest.param(["UAIP.Core.HealthCheck", "{}"], True, "command", id="command_with_params_json"),
    pytest.param(
        ["UAIP.Core.HealthCheck", "--params-file", "body.json"], True, "command", id="command_with_params_file"
    ),
    pytest.param(
        ["UAIP.Core.HealthCheck", "{}", "--params-file", "body.json"],
        False,
        None,
        id="command_params_json_and_params_file_conflict",
    ),
    pytest.param(["UAIP.Core.HealthCheck", "--port", "9000"], True, "command", id="command_with_port"),
    pytest.param(["UAIP.Core.HealthCheck", "--keep-request"], True, "command", id="command_with_keep_request"),
    pytest.param(["UAIP.Core.HealthCheck", "--timeout", "600"], True, "command", id="command_with_timeout"),
    pytest.param(
        ["UAIP.Core.HealthCheck", "{}", "--timeout", "600", "--port", "9000"],
        True,
        "command",
        id="command_with_params_json_timeout_and_port",
    ),
    pytest.param(["UAIP.Core.HealthCheck", "--timeout", "0"], False, None, id="command_with_timeout_below_range"),
    pytest.param(
        ["--scenario-file", "s.json", "--timeout", "600"], False, None, id="scenario_and_timeout_conflict"
    ),
    pytest.param(
        ["UAIP.Core.HealthCheck", "--scenario-file", "s.json"],
        False,
        None,
        id="command_and_scenario_file_conflict",
    ),
    pytest.param([], False, None, id="neither_command_nor_scenario_file"),
    pytest.param(["--scenario-file", "s.json"], True, "scenario", id="scenario_only"),
    pytest.param(["--scenario-file", "s.json", "--port", "9000"], True, "scenario", id="scenario_with_port"),
    pytest.param(
        ["--scenario-file", "s.json", "--keep-request"], True, "scenario", id="scenario_with_keep_request"
    ),
    pytest.param(
        ["--scenario-file", "s.json", "extra-command"], False, None, id="scenario_and_command_conflict"
    ),
    pytest.param(
        ["--scenario-file", "s.json", "--params-file", "body.json"],
        False,
        None,
        id="scenario_and_params_file_conflict",
    ),
]


@pytest.mark.parametrize("argv, expect_ok, mode", _MODE_TABLE)
def test_parse_arguments_mode_and_argument_combinations(argv, expect_ok, mode, capsys):
    if not expect_ok:
        with pytest.raises(SystemExit) as exc_info:
            exec_module.parse_arguments(argv)
        assert exc_info.value.code == 2
        capsys.readouterr()  # drain argparse's usage/error text
        return

    args = exec_module.parse_arguments(argv)
    if mode == "scenario":
        assert args.scenario_file is not None
    else:
        assert args.command is not None


def test_parse_arguments_rejects_abbreviated_long_options():
    # allow_abbrev=False: a skill's exact spelling of --port is the only one
    # this tool accepts, so an abbreviation like --po must not silently work.
    with pytest.raises(SystemExit) as exc_info:
        exec_module.parse_arguments(["UAIP.Core.HealthCheck", "--po", "9000"])

    assert exc_info.value.code == 2


@pytest.mark.parametrize("port_text", ["0", "65536", "-1", "abc", "1.5"])
def test_parse_port_rejects_out_of_range_or_non_numeric_values(port_text):
    with pytest.raises(argparse.ArgumentTypeError):
        exec_module.parse_port(port_text)


@pytest.mark.parametrize("port_text, expected", [("1", 1), ("65535", 65535), ("8765", 8765)])
def test_parse_port_accepts_the_boundary_and_a_typical_value(port_text, expected):
    assert exec_module.parse_port(port_text) == expected


@pytest.mark.parametrize("timeout_text", ["0", "1801", "-1", "abc", "1.5", ""])
def test_parse_timeout_rejects_out_of_range_or_non_integer_values(timeout_text):
    with pytest.raises(argparse.ArgumentTypeError):
        exec_module.parse_timeout(timeout_text)


@pytest.mark.parametrize("timeout_text, expected", [("1", 1), ("1800", 1800), ("630", 630)])
def test_parse_timeout_accepts_the_boundary_and_a_typical_value(timeout_text, expected):
    assert exec_module.parse_timeout(timeout_text) == expected


def test_parse_arguments_scenario_with_timeout_names_the_conflicting_option(capsys):
    # Refused rather than ignored: the scenario route reads no response window,
    # so accepting the option would promise a wait nothing honours.
    with pytest.raises(SystemExit) as exc_info:
        exec_module.parse_arguments(["--scenario-file", "s.json", "--timeout", "600"])

    assert exc_info.value.code == 2
    assert "--timeout" in capsys.readouterr().err


def test_parse_arguments_leaves_timeout_unset_when_not_given():
    args = exec_module.parse_arguments(["UAIP.Core.HealthCheck"])

    assert args.timeout is None


# ---------------------------------------------------------------------------
# resolve_project_root(): the "exactly one .uproject" rule, now built on the
# shared uaip_project_root module.
# ---------------------------------------------------------------------------


def test_resolve_project_root_accepts_exactly_one_uproject(tmp_path):
    (tmp_path / "Game.uproject").write_text("{}", encoding="utf-8")

    assert exec_module.resolve_project_root(tmp_path) == tmp_path


def test_resolve_project_root_rejects_zero_uprojects(tmp_path):
    with pytest.raises(exec_module.InputRejected, match="No .uproject file"):
        exec_module.resolve_project_root(tmp_path)


def test_resolve_project_root_rejects_two_or_more_uprojects(tmp_path):
    (tmp_path / "A.uproject").write_text("{}", encoding="utf-8")
    (tmp_path / "B.uproject").write_text("{}", encoding="utf-8")

    with pytest.raises(exec_module.InputRejected, match="2 .uproject files"):
        exec_module.resolve_project_root(tmp_path)


def test_resolve_project_root_delegates_to_the_shared_search(tmp_path, monkeypatch):
    # resolve_project_root() is now built on
    # uaip_project_root.find_single_uproject(), the same search
    # launch_editor.py's find_uproject() uses, instead of
    # re-implementing the glob-and-sort itself.
    (tmp_path / "Game.uproject").write_text("{}", encoding="utf-8")
    calls = []
    real_find = exec_module.uaip_project_root.find_single_uproject

    def _spy(directory):
        calls.append(directory)
        return real_find(directory)

    monkeypatch.setattr(exec_module.uaip_project_root, "find_single_uproject", _spy)

    exec_module.resolve_project_root(tmp_path)

    assert calls == [tmp_path]


# ---------------------------------------------------------------------------
# validate_request_file(): every input rule, including the identity
# comparisons (case difference, hard link) and the containment checks
# (junction, alternate data stream, escape, missing folder).
# ---------------------------------------------------------------------------


def test_validate_request_file_accepts_a_file_inside_requests(tmp_path):
    project_root = _make_project(tmp_path)
    request_file = _write_request_file(project_root, "body.json")

    real_file = exec_module.validate_request_file(project_root, "Saved/UAIP/Requests/body.json")

    assert real_file == request_file.resolve()


def test_validate_request_file_accepts_a_pre_existing_lowercase_requests_directory(tmp_path):
    # In earlier versions this folder was spelled all lowercase. A project
    # whose folder was created by an older build of this tool set must keep
    # working: the real-path comparison in validate_request_file() runs
    # through os.path.normcase, so a case difference alone must not
    # turn into "not inside Saved/UAIP/Requests".
    project_root = tmp_path / "project"
    (project_root / "Saved" / "UAIP" / "requests").mkdir(parents=True)
    (project_root / "Game.uproject").write_text("{}", encoding="utf-8")
    request_file = project_root / "Saved" / "UAIP" / "requests" / "body.json"
    request_file.write_text("{}", encoding="utf-8")

    real_file = exec_module.validate_request_file(project_root, "Saved/UAIP/Requests/body.json")

    assert real_file == request_file.resolve()


def test_validate_request_file_accepts_a_drive_letter_colon_in_an_absolute_path(tmp_path):
    project_root = _make_project(tmp_path)
    request_file = _write_request_file(project_root, "body.json")

    real_file = exec_module.validate_request_file(project_root, str(request_file))

    assert real_file == request_file.resolve()


def test_validate_request_file_uses_project_root_not_the_live_working_directory(tmp_path, monkeypatch):
    project_root = _make_project(tmp_path)
    request_file = _write_request_file(project_root, "body.json")

    # Move the live working directory to project_root's parent, simulating a
    # caller that changed directories after resolve_project_root() picked
    # project_root. A relative request-file argument must still resolve
    # against the project_root argument, never against whatever os.getcwd()
    # reports at the moment it is validated.
    monkeypatch.chdir(project_root.parent)

    real_file = exec_module.validate_request_file(project_root, "Saved/UAIP/Requests/body.json")

    assert real_file == request_file.resolve()


def test_validate_request_file_rejects_an_empty_path(tmp_path):
    project_root = _make_project(tmp_path)

    with pytest.raises(exec_module.InputRejected, match="empty"):
        exec_module.validate_request_file(project_root, "")


def test_validate_request_file_rejects_alternate_data_stream_marker(tmp_path):
    project_root = _make_project(tmp_path)

    with pytest.raises(exec_module.InputRejected, match="alternate data streams"):
        exec_module.validate_request_file(project_root, "Saved/UAIP/Requests/body.json::$DATA")


def test_validate_request_file_rejects_a_missing_file(tmp_path):
    project_root = _make_project(tmp_path)

    with pytest.raises(exec_module.InputRejected, match="does not exist"):
        exec_module.validate_request_file(project_root, "Saved/UAIP/Requests/missing.json")


def test_validate_request_file_rejects_the_editor_token_file(tmp_path):
    project_root = _make_project(tmp_path)
    _write_token(project_root, uaip_paths.EDITOR_TOKEN_FILENAME, VALID_TOKEN)

    with pytest.raises(exec_module.InputRejected, match="credential file"):
        exec_module.validate_request_file(project_root, f"Saved/UAIP/{uaip_paths.EDITOR_TOKEN_FILENAME}")


def test_validate_request_file_rejects_the_runtime_token_file(tmp_path):
    project_root = _make_project(tmp_path)
    _write_token(project_root, uaip_paths.RUNTIME_TOKEN_FILENAME, VALID_TOKEN)

    with pytest.raises(exec_module.InputRejected, match="credential file"):
        exec_module.validate_request_file(project_root, f"Saved/UAIP/{uaip_paths.RUNTIME_TOKEN_FILENAME}")


def test_validate_request_file_rejects_a_case_different_path_to_the_token_file(tmp_path):
    # NTFS is case-insensitive: a different-case spelling resolves to the
    # same real file, so the credential-file check must still catch it.
    project_root = _make_project(tmp_path)
    _write_token(project_root, uaip_paths.EDITOR_TOKEN_FILENAME, VALID_TOKEN)

    with pytest.raises(exec_module.InputRejected, match="credential file"):
        exec_module.validate_request_file(project_root, "Saved/UAIP/editorhttpauthtoken.txt")


@requires_hardlinks
def test_validate_request_file_rejects_a_hard_link_to_the_token_file(tmp_path):
    project_root = _make_project(tmp_path)
    _write_token(project_root, uaip_paths.EDITOR_TOKEN_FILENAME, VALID_TOKEN)
    token_path = uaip_paths.uaip_dir(project_root) / uaip_paths.EDITOR_TOKEN_FILENAME
    link_path = project_root / "Saved" / "UAIP" / "Requests" / "linked-token.json"
    os.link(token_path, link_path)

    with pytest.raises(exec_module.InputRejected, match="credential file"):
        exec_module.validate_request_file(project_root, "Saved/UAIP/Requests/linked-token.json")


def test_validate_request_file_rejects_an_instance_secret_file(tmp_path):
    project_root = _make_project(tmp_path)
    secrets_dir = uaip_paths.uaip_dir(project_root) / uaip_paths.INSTANCE_SECRETS_EDITOR_SUBDIRECTORY
    secrets_dir.mkdir(parents=True)
    secret_path = secrets_dir / f"{uaip_paths.DEFAULT_EDITOR_PORT}{uaip_paths.INSTANCE_SECRET_FILE_EXTENSION}"
    secret_path.write_text("A" * 64, encoding="utf-8")

    with pytest.raises(exec_module.InputRejected, match="identity secret file"):
        exec_module.validate_request_file(project_root, str(secret_path))


def test_validate_request_file_rejects_a_file_outside_the_requests_directory(tmp_path):
    project_root = _make_project(tmp_path)
    stray = project_root / "Saved" / "UAIP" / "stray.json"
    stray.write_text("{}", encoding="utf-8")

    with pytest.raises(exec_module.InputRejected, match="not inside"):
        exec_module.validate_request_file(project_root, "Saved/UAIP/stray.json")


def test_validate_request_file_rejects_the_requests_directory_itself(tmp_path):
    project_root = _make_project(tmp_path)

    with pytest.raises(exec_module.InputRejected, match="not inside"):
        exec_module.validate_request_file(project_root, "Saved/UAIP/Requests")


def test_validate_request_file_never_deletes_a_rejected_path(tmp_path):
    project_root = _make_project(tmp_path)
    stray = project_root / "Saved" / "UAIP" / "stray.json"
    stray.write_text("{}", encoding="utf-8")

    with pytest.raises(exec_module.InputRejected):
        exec_module.validate_request_file(project_root, "Saved/UAIP/stray.json")

    assert stray.exists()


@requires_junctions
def test_validate_request_file_rejects_requests_directory_replaced_by_a_junction(tmp_path):
    project_root = tmp_path / "project"
    (project_root / "Saved" / "UAIP").mkdir(parents=True)
    (project_root / "Game.uproject").write_text("{}", encoding="utf-8")
    real_target = tmp_path / "outside-requests"
    real_target.mkdir()
    (real_target / "body.json").write_text("{}", encoding="utf-8")
    requests_link = project_root / "Saved" / "UAIP" / "Requests"
    _create_junction(requests_link, real_target)

    try:
        with pytest.raises(exec_module.InputRejected, match="symbolic link or junction"):
            exec_module.validate_request_file(project_root, "Saved/UAIP/Requests/body.json")
    finally:
        os.rmdir(requests_link)


# ---------------------------------------------------------------------------
# parse_json_object() / read_stdin_object() / load_request_file(): JSON
# reading, including the RecursionError -> "nested too deeply" translation.
# ---------------------------------------------------------------------------


def test_parse_json_object_accepts_an_object():
    assert exec_module.parse_json_object('{"a": 1}', "origin") == {"a": 1}


def test_parse_json_object_rejects_a_non_object():
    with pytest.raises(exec_module.InputRejected, match="must be a JSON object"):
        exec_module.parse_json_object("[1, 2]", "origin")


def test_parse_json_object_rejects_invalid_syntax():
    with pytest.raises(exec_module.InputRejected, match="not valid JSON"):
        exec_module.parse_json_object("{not json", "origin")


def test_parse_json_object_rejects_deeply_nested_input():
    deeply_nested = "[" * 6000 + "]" * 6000
    with pytest.raises(exec_module.InputRejected, match="nested too deeply"):
        exec_module.parse_json_object(deeply_nested, "origin")


def test_read_stdin_object_reads_a_valid_object(monkeypatch):
    monkeypatch.setattr(sys, "stdin", _FakeStdin(json.dumps({"a": 1}).encode("utf-8")))

    assert exec_module.read_stdin_object() == {"a": 1}


def test_read_stdin_object_rejects_input_over_the_shared_json_limit(monkeypatch):
    oversized = b"{" + b" " * (exec_module.MAX_STDIN_BYTES + 1) + b"}"
    monkeypatch.setattr(sys, "stdin", _FakeStdin(oversized))

    with pytest.raises(exec_module.InputRejected, match="exceeded"):
        exec_module.read_stdin_object()


# ---------------------------------------------------------------------------
# discard_request_file() / read_request_object(): request-file deletion --
# gone by default, kept with --keep-request, and never touched for stdin.
# ---------------------------------------------------------------------------


def test_discard_request_file_removes_the_resolved_real_path(tmp_path):
    project_root = _make_project(tmp_path)
    request_file = _write_request_file(project_root, "body.json")
    out = exec_module.Output(None)

    exec_module.discard_request_file(out, request_file)

    assert not request_file.exists()


def test_read_request_object_deletes_the_file_by_default(tmp_path):
    project_root = _make_project(tmp_path)
    request_file = _write_request_file(project_root, "body.json", '{"a": 1}')
    out = exec_module.Output(None)

    loaded = exec_module.read_request_object(
        out, project_root, "Saved/UAIP/Requests/body.json", keep_request=False
    )

    assert loaded == {"a": 1}
    assert not request_file.exists()


def test_read_request_object_keeps_the_file_when_asked(tmp_path, capsys):
    project_root = _make_project(tmp_path)
    request_file = _write_request_file(project_root, "body.json", '{"a": 1}')
    out = exec_module.Output(None)

    loaded = exec_module.read_request_object(
        out, project_root, "Saved/UAIP/Requests/body.json", keep_request=True
    )

    assert loaded == {"a": 1}
    assert request_file.exists()
    assert "kept" in capsys.readouterr().out


def test_read_request_object_reads_stdin_without_touching_any_file(tmp_path, monkeypatch):
    project_root = _make_project(tmp_path)
    monkeypatch.setattr(sys, "stdin", _FakeStdin(b'{"a": 1}'))
    out = exec_module.Output(None)

    loaded = exec_module.read_request_object(out, project_root, "-", keep_request=False)

    assert loaded == {"a": 1}


# ---------------------------------------------------------------------------
# encode_body(): the assembled-body boundary of each route (64 KiB for a
# command, 1 MiB for a scenario, matching the editor's caps).
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "limit_name",
    ["MAX_REQUEST_BODY_BYTES", "MAX_SCENARIO_REQUEST_BODY_BYTES"],
)
def test_encode_body_accepts_exactly_the_byte_limit(limit_name: str) -> None:
    """A body of exactly the route's cap is encoded and returned unchanged."""
    limit = getattr(exec_module, limit_name)
    payload = _payload_of_exact_size(limit)

    body = exec_module.encode_body(payload, limit)

    assert len(body) == limit


@pytest.mark.parametrize(
    "limit_name",
    ["MAX_REQUEST_BODY_BYTES", "MAX_SCENARIO_REQUEST_BODY_BYTES"],
)
def test_encode_body_rejects_one_byte_over_the_limit(limit_name: str) -> None:
    """One byte over the route's cap is refused, and the message names that cap."""
    limit = getattr(exec_module, limit_name)
    payload = _payload_of_exact_size(limit + 1)

    with pytest.raises(exec_module.InputRejected, match=f"over the editor's {limit}-byte limit"):
        exec_module.encode_body(payload, limit)


def test_body_limits_match_the_editor_caps() -> None:
    """The client caps equal the editor's: 64 KiB for /commands, 1 MiB for /scenarios.

    A smaller client cap refuses requests the editor would accept; a larger one
    sends requests that end in a 413.
    """
    assert exec_module.MAX_REQUEST_BODY_BYTES == 64 * 1024
    assert exec_module.MAX_SCENARIO_REQUEST_BODY_BYTES == 1024 * 1024


# ---------------------------------------------------------------------------
# prepare_request(): command vs. scenario envelope construction.
# ---------------------------------------------------------------------------


def test_prepare_request_command_mode_with_inline_params(tmp_path):
    project_root = _make_project(tmp_path)
    out = exec_module.Output(None)
    args = exec_module.parse_arguments(["UAIP.Core.HealthCheck", '{"x": 1}'])

    prepared = exec_module.prepare_request(out, args, project_root)

    assert prepared.path == exec_module.PATH_COMMANDS
    assert prepared.success_key == exec_module.RESPONSE_KEY_SUCCESS
    assert prepared.timeout == exec_module.COMMAND_TIMEOUT_SECONDS
    assert json.loads(prepared.body) == {
        exec_module.REQUEST_KEY_COMMAND: "UAIP.Core.HealthCheck",
        exec_module.REQUEST_KEY_PARAMS: {"x": 1},
    }


def test_prepare_request_command_mode_with_no_params_sends_an_empty_object(tmp_path):
    project_root = _make_project(tmp_path)
    out = exec_module.Output(None)
    args = exec_module.parse_arguments(["UAIP.Core.HealthCheck"])

    prepared = exec_module.prepare_request(out, args, project_root)

    assert json.loads(prepared.body)[exec_module.REQUEST_KEY_PARAMS] == {}


def test_prepare_request_without_timeout_sends_no_timeout_field_and_keeps_the_default_wait(tmp_path):
    project_root = _make_project(tmp_path)
    out = exec_module.Output(None)
    args = exec_module.parse_arguments(["UAIP.Core.HealthCheck", '{"x": 1}'])

    prepared = exec_module.prepare_request(out, args, project_root)

    # The request is exactly what it was before --timeout existed, so the
    # editor applies its own default window.
    assert exec_module.REQUEST_KEY_TIMEOUT_SECONDS not in json.loads(prepared.body)
    assert prepared.timeout == exec_module.COMMAND_TIMEOUT_SECONDS


def test_default_command_wait_is_the_editor_window_plus_the_margin():
    # Pins the historical 130 seconds, derived now from its two parts.
    assert exec_module.COMMAND_TIMEOUT_SECONDS == 130.0
    assert exec_module.COMMAND_TIMEOUT_SECONDS == (
        exec_module.EDITOR_COMMAND_TIMEOUT_SECONDS + exec_module.COMMAND_TIMEOUT_MARGIN_SECONDS
    )


@pytest.mark.parametrize("timeout_seconds", [1, 630, 1800])
def test_prepare_request_with_timeout_sends_it_at_the_top_level_and_waits_longer(tmp_path, timeout_seconds):
    project_root = _make_project(tmp_path)
    out = exec_module.Output(None)
    args = exec_module.parse_arguments(
        ["UAIP.Editor.Execution.RunAutomationTest", '{"TestName": "UAIP.Core.", "TimeoutSec": 600}',
         "--timeout", str(timeout_seconds)]
    )

    prepared = exec_module.prepare_request(out, args, project_root)
    body = json.loads(prepared.body)

    assert body == {
        exec_module.REQUEST_KEY_COMMAND: "UAIP.Editor.Execution.RunAutomationTest",
        exec_module.REQUEST_KEY_PARAMS: {"TestName": "UAIP.Core.", "TimeoutSec": 600},
        exec_module.REQUEST_KEY_TIMEOUT_SECONDS: timeout_seconds,
    }
    # A JSON number, never a string: the editor refuses "630" with InvalidParams.
    assert isinstance(body[exec_module.REQUEST_KEY_TIMEOUT_SECONDS], int)
    # Beside Params, not inside it.
    assert exec_module.REQUEST_KEY_TIMEOUT_SECONDS not in body[exec_module.REQUEST_KEY_PARAMS]
    assert prepared.payload == body
    assert prepared.timeout == timeout_seconds + exec_module.COMMAND_TIMEOUT_MARGIN_SECONDS
    # Leave time to receive the editor's timeout response before the client deadline.
    assert prepared.timeout > timeout_seconds


def test_prepare_request_with_timeout_and_params_file(tmp_path):
    project_root = _make_project(tmp_path)
    _write_request_file(project_root, "body.json", '{"y": 2}')
    out = exec_module.Output(None)
    args = exec_module.parse_arguments(
        ["UAIP.Core.HealthCheck", "--params-file", "Saved/UAIP/Requests/body.json", "--timeout", "300"]
    )

    prepared = exec_module.prepare_request(out, args, project_root)
    body = json.loads(prepared.body)

    assert body[exec_module.REQUEST_KEY_PARAMS] == {"y": 2}
    assert body[exec_module.REQUEST_KEY_TIMEOUT_SECONDS] == 300
    assert prepared.timeout == 300 + exec_module.COMMAND_TIMEOUT_MARGIN_SECONDS


def test_send_request_waits_for_the_prepared_timeout(tmp_path, monkeypatch):
    # The wait handed to the connection is the prepared one, so --timeout
    # reaches the socket and the deadline rather than stopping at the
    # PreparedRequest.
    project_root = _make_project(tmp_path)
    out = exec_module.Output(None)
    args = exec_module.parse_arguments(["UAIP.Core.HealthCheck", "--timeout", "600"])
    prepared = exec_module.prepare_request(out, args, project_root)

    seen_timeouts: list[float] = []

    def _refuse(request, timeout):
        seen_timeouts.append(timeout)
        raise ConnectionRefusedError("refused")

    monkeypatch.setattr(exec_module.uaip_validation, "open_local", _refuse)
    endpoint = exec_module.VerifiedEndpoint(port=8765, auth_required=False)

    exec_module.send_request(out, project_root, endpoint, prepared)

    assert seen_timeouts == [600 + exec_module.COMMAND_TIMEOUT_MARGIN_SECONDS]


def test_prepare_request_command_mode_reads_params_file_and_deletes_it(tmp_path):
    project_root = _make_project(tmp_path)
    _write_request_file(project_root, "body.json", '{"y": 2}')
    out = exec_module.Output(None)
    args = exec_module.parse_arguments(
        ["UAIP.Core.HealthCheck", "--params-file", "Saved/UAIP/Requests/body.json"]
    )

    prepared = exec_module.prepare_request(out, args, project_root)

    assert json.loads(prepared.body)[exec_module.REQUEST_KEY_PARAMS] == {"y": 2}
    assert not (project_root / "Saved" / "UAIP" / "Requests" / "body.json").exists()


def test_prepare_request_scenario_mode_sends_the_file_content_unwrapped(tmp_path):
    project_root = _make_project(tmp_path)
    scenario = {"Steps": [{"Command": "A"}, {"Command": "B"}]}
    _write_request_file(project_root, "scenario.json", json.dumps(scenario))
    out = exec_module.Output(None)
    args = exec_module.parse_arguments(["--scenario-file", "Saved/UAIP/Requests/scenario.json"])

    prepared = exec_module.prepare_request(out, args, project_root)

    assert prepared.path == exec_module.PATH_SCENARIOS
    assert prepared.success_key == exec_module.RESPONSE_KEY_ALL_STEPS_SUCCEEDED
    assert prepared.timeout == exec_module.SCENARIO_TIMEOUT_SECONDS
    assert json.loads(prepared.body) == scenario
    assert prepared.payload == scenario


def test_prepare_request_scenario_mode_accepts_a_body_over_the_command_cap(tmp_path: Path) -> None:
    """A scenario is held to the scenario cap, so a body over the command cap is sent."""
    project_root = _make_project(tmp_path)
    padding = "a" * (exec_module.MAX_REQUEST_BODY_BYTES + 1)
    scenario = {"Steps": [{"Command": "A", "Params": {"pad": padding}}]}
    _write_request_file(project_root, "scenario.json", json.dumps(scenario))
    out = exec_module.Output(None)
    args = exec_module.parse_arguments(["--scenario-file", "Saved/UAIP/Requests/scenario.json"])

    prepared = exec_module.prepare_request(out, args, project_root)

    assert len(prepared.body) > exec_module.MAX_REQUEST_BODY_BYTES
    assert json.loads(prepared.body) == scenario


def test_prepare_request_command_mode_still_refuses_a_body_over_the_command_cap(tmp_path: Path) -> None:
    """A command keeps the single-command cap: one byte over it is refused before sending."""
    project_root = _make_project(tmp_path)
    params = {"pad": "a" * (exec_module.MAX_REQUEST_BODY_BYTES + 1)}
    _write_request_file(project_root, "body.json", json.dumps(params))
    out = exec_module.Output(None)
    args = exec_module.parse_arguments(
        ["UAIP.Core.HealthCheck", "--params-file", "Saved/UAIP/Requests/body.json"]
    )

    expected_message = f"over the editor's {exec_module.MAX_REQUEST_BODY_BYTES}-byte limit"
    with pytest.raises(exec_module.InputRejected, match=expected_message):
        exec_module.prepare_request(out, args, project_root)


# ---------------------------------------------------------------------------
# select_endpoint() / accept_verification() / reverify_endpoint(): port
# decision, verification-failure guidance for every InstanceProofFailure, and
# the MCP-only / explicit-port-never-falls-back rules.
# ---------------------------------------------------------------------------


def test_exec_host_is_a_loopback_host():
    assert exec_module.EXEC_HOST in uaip_validation.LOOPBACK_HOSTS


def test_exec_host_is_the_literal_ipv4_loopback_address():
    # Not "localhost": resolving it tries the IPv6 loopback (::1) first,
    # which a real editor never answers on, costing a refused-connection
    # retry on every request this tool makes.
    assert exec_module.EXEC_HOST == "127.0.0.1"


def test_select_endpoint_uses_only_the_explicit_port_and_never_falls_back(tmp_path, monkeypatch):
    calls = []

    def _fake_verify_port(project_root, port):
        calls.append(port)
        return _proof_fail(uaip_paths.InstanceProofFailure.UNREACHABLE)

    monkeypatch.setattr(exec_module, "verify_port", _fake_verify_port)
    out = exec_module.Output(None)

    endpoint = exec_module.select_endpoint(out, tmp_path, 9999)

    assert endpoint is None
    assert calls == [9999]  # never tries the launch record or the default port


def test_select_endpoint_accepts_a_verified_explicit_port(tmp_path, monkeypatch):
    monkeypatch.setattr(exec_module, "verify_port", lambda project_root, port: _proof_ok(auth_required=True))
    out = exec_module.Output(None)

    endpoint = exec_module.select_endpoint(out, tmp_path, 9999)

    assert endpoint == exec_module.VerifiedEndpoint(port=9999, auth_required=True)


def test_select_endpoint_uses_a_verified_launch_record_port(tmp_path, monkeypatch):
    monkeypatch.setattr(exec_module.uaip_launch_record, "read_launch_record_port", lambda project_root: 9001)
    monkeypatch.setattr(
        exec_module,
        "verify_port",
        lambda project_root, port: _proof_ok() if port == 9001 else _proof_fail(
            uaip_paths.InstanceProofFailure.UNREACHABLE
        ),
    )
    out = exec_module.Output(None)

    endpoint = exec_module.select_endpoint(out, tmp_path, None)

    assert endpoint == exec_module.VerifiedEndpoint(port=9001, auth_required=True)


def test_select_endpoint_falls_back_to_the_default_port_when_the_record_does_not_verify(
    tmp_path, monkeypatch, capsys
):
    calls = []

    def _fake_verify_port(project_root, port):
        calls.append(port)
        if port == 9001:
            return _proof_fail(uaip_paths.InstanceProofFailure.UNREACHABLE)
        return _proof_ok()

    monkeypatch.setattr(exec_module.uaip_launch_record, "read_launch_record_port", lambda project_root: 9001)
    monkeypatch.setattr(exec_module, "verify_port", _fake_verify_port)
    out = exec_module.Output(None)

    endpoint = exec_module.select_endpoint(out, tmp_path, None)

    assert endpoint == exec_module.VerifiedEndpoint(port=exec_module.DEFAULT_PORT, auth_required=True)
    assert calls == [9001, exec_module.DEFAULT_PORT]
    assert "did not verify" in capsys.readouterr().err


def test_select_endpoint_does_not_fall_back_when_the_record_port_verifies_as_mcp_only(
    tmp_path, monkeypatch, capsys
):
    calls = []

    def _fake_verify_port(project_root, port):
        calls.append(port)
        return _proof_ok(mode=uaip_paths.INSTANCE_PROOF_MODE_MCP_ONLY, auth_required=False)

    monkeypatch.setattr(exec_module.uaip_launch_record, "read_launch_record_port", lambda project_root: 9001)
    monkeypatch.setattr(exec_module, "verify_port", _fake_verify_port)
    out = exec_module.Output(None)

    endpoint = exec_module.select_endpoint(out, tmp_path, None)

    assert endpoint is None
    assert calls == [9001]  # verified as this project's editor; no fallback to 8765
    assert exec_module.MESSAGE_MCP_MODE in capsys.readouterr().err


def test_select_endpoint_checks_the_default_port_when_no_record_exists(tmp_path, monkeypatch):
    calls = []

    def _fake_verify_port(project_root, port):
        calls.append(port)
        return _proof_ok()

    monkeypatch.setattr(exec_module.uaip_launch_record, "read_launch_record_port", lambda project_root: None)
    monkeypatch.setattr(exec_module, "verify_port", _fake_verify_port)
    out = exec_module.Output(None)

    endpoint = exec_module.select_endpoint(out, tmp_path, None)

    assert endpoint == exec_module.VerifiedEndpoint(port=exec_module.DEFAULT_PORT, auth_required=True)
    assert calls == [exec_module.DEFAULT_PORT]


def test_select_endpoint_skips_the_record_branch_when_the_record_names_the_default_port(tmp_path, monkeypatch):
    calls = []

    def _fake_verify_port(project_root, port):
        calls.append(port)
        return _proof_ok()

    monkeypatch.setattr(
        exec_module.uaip_launch_record, "read_launch_record_port", lambda project_root: exec_module.DEFAULT_PORT
    )
    monkeypatch.setattr(exec_module, "verify_port", _fake_verify_port)
    out = exec_module.Output(None)

    endpoint = exec_module.select_endpoint(out, tmp_path, None)

    assert endpoint == exec_module.VerifiedEndpoint(port=exec_module.DEFAULT_PORT, auth_required=True)
    assert calls == [exec_module.DEFAULT_PORT]  # verified exactly once, not twice


@pytest.mark.parametrize(
    "failure, expected_fragment",
    [
        (uaip_paths.InstanceProofFailure.UNREACHABLE, "Nothing answered"),
        (uaip_paths.InstanceProofFailure.ROUTE_NOT_FOUND, "predates that check"),
        (uaip_paths.InstanceProofFailure.SECRET_UNAVAILABLE, "no identity file"),
        (uaip_paths.InstanceProofFailure.PROOF_MISMATCH, "another program"),
        (uaip_paths.InstanceProofFailure.PORT_MISMATCH, "different port"),
        (uaip_paths.InstanceProofFailure.MALFORMED_RESPONSE, "not in the expected form"),
    ],
)
def test_select_endpoint_reports_the_guidance_for_each_verification_failure(
    tmp_path, monkeypatch, capsys, failure, expected_fragment
):
    monkeypatch.setattr(exec_module, "verify_port", lambda project_root, port: _proof_fail(failure))
    out = exec_module.Output(None)

    endpoint = exec_module.select_endpoint(out, tmp_path, 8765)

    assert endpoint is None
    assert expected_fragment in capsys.readouterr().err


def test_reverify_endpoint_re_checks_the_same_port_with_no_fallback(tmp_path, monkeypatch):
    calls = []

    def _fake_verify_port(project_root, port):
        calls.append(port)
        return _proof_ok(auth_required=False)

    monkeypatch.setattr(exec_module, "verify_port", _fake_verify_port)
    out = exec_module.Output(None)
    endpoint = exec_module.VerifiedEndpoint(port=9001, auth_required=True)

    refreshed = exec_module.reverify_endpoint(out, tmp_path, endpoint)

    assert refreshed == exec_module.VerifiedEndpoint(port=9001, auth_required=False)
    assert calls == [9001]


def test_reverify_endpoint_returns_none_when_the_editor_can_no_longer_be_verified(tmp_path, monkeypatch):
    monkeypatch.setattr(
        exec_module, "verify_port", lambda project_root, port: _proof_fail(uaip_paths.InstanceProofFailure.UNREACHABLE)
    )
    out = exec_module.Output(None)
    endpoint = exec_module.VerifiedEndpoint(port=9001, auth_required=True)

    assert exec_module.reverify_endpoint(out, tmp_path, endpoint) is None


# ---------------------------------------------------------------------------
# confirm_credential() / build_request() / open_endpoint(): AuthRequired
# false never reads or sends a token; AuthRequired true fails closed without
# a usable token file.
# ---------------------------------------------------------------------------


def test_confirm_credential_skips_token_lookup_when_not_required(tmp_path, monkeypatch):
    def _forbidden_read_token(*args, **kwargs):
        raise AssertionError("read_token must not be called when AuthRequired is false.")

    monkeypatch.setattr(uaip_paths, "read_token", _forbidden_read_token)
    out = exec_module.Output(None)
    endpoint = exec_module.VerifiedEndpoint(port=8765, auth_required=False)

    assert exec_module.confirm_credential(out, tmp_path, endpoint) is True


def test_confirm_credential_reads_a_token_when_required(tmp_path):
    project_root = _make_project(tmp_path)
    _write_token(project_root, uaip_paths.EDITOR_TOKEN_FILENAME, VALID_TOKEN)
    out = exec_module.Output(VALID_TOKEN)
    endpoint = exec_module.VerifiedEndpoint(port=uaip_paths.DEFAULT_EDITOR_PORT, auth_required=True)

    assert exec_module.confirm_credential(out, project_root, endpoint) is True


def test_confirm_credential_fails_closed_when_no_token_file_exists(tmp_path, capsys):
    out = exec_module.Output(None)
    endpoint = exec_module.VerifiedEndpoint(port=uaip_paths.DEFAULT_EDITOR_PORT, auth_required=True)

    assert exec_module.confirm_credential(out, tmp_path, endpoint) is False
    assert "no token file was found" in capsys.readouterr().err


def test_build_request_attaches_no_authorization_header_when_not_required(tmp_path):
    endpoint = exec_module.VerifiedEndpoint(port=8765, auth_required=False)

    request = exec_module.build_request("http://127.0.0.1:8765/uaip/commands", tmp_path, endpoint)

    assert request.has_header("Authorization") is False


def test_build_request_attaches_authorization_header_when_required(tmp_path):
    project_root = _make_project(tmp_path)
    _write_token(project_root, uaip_paths.EDITOR_TOKEN_FILENAME, VALID_TOKEN)
    endpoint = exec_module.VerifiedEndpoint(port=uaip_paths.DEFAULT_EDITOR_PORT, auth_required=True)
    url = exec_module.endpoint_url(uaip_paths.DEFAULT_EDITOR_PORT, exec_module.PATH_COMMANDS)

    request = exec_module.build_request(url, project_root, endpoint)

    assert request.get_header("Authorization") == f"Bearer {VALID_TOKEN}"


# ---------------------------------------------------------------------------
# Deadline / stream_bounded() / read_bounded(): the wall-clock budget and the
# chunked-read primitives it drives, tested with fake streams (no sockets).
# ---------------------------------------------------------------------------


def test_deadline_reports_not_expired_with_time_remaining():
    deadline = exec_module.Deadline(10.0)

    assert deadline.expired() is False
    assert 0.0 < deadline.remaining() <= 10.0


def test_deadline_reports_expired_for_a_non_positive_budget():
    deadline = exec_module.Deadline(-1.0)

    assert deadline.expired() is True
    assert deadline.remaining() == 0.0


class _FixedStream:
    """A stream whose read1() hands out fixed pieces, then empty (EOF)."""

    def __init__(self, pieces: list[bytes]) -> None:
        self._pieces = list(pieces)

    def read1(self, size: int) -> bytes:
        return self._pieces.pop(0) if self._pieces else b""


class _NeverEndingStream:
    """A stream whose read1() always has more to give, simulating a peer a
    real socket read would block on instead - stream_bounded() must still
    stop once the deadline passes."""

    def read1(self, size: int) -> bytes:
        return b"x"


def test_stream_bounded_stops_at_the_deadline():
    sink: list[bytes] = []

    _total, stop = exec_module.stream_bounded(
        _NeverEndingStream(), 10_000_000, exec_module.Deadline(0.05), sink.append
    )

    assert stop is exec_module.ReadStop.DEADLINE


def test_stream_bounded_withholds_the_piece_that_would_cross_the_limit():
    sink: list[bytes] = []
    stream = _FixedStream([b"a" * 5, b"b" * 5, b""])

    total, stop = exec_module.stream_bounded(stream, 7, exec_module.Deadline(5.0), sink.append)

    assert stop is exec_module.ReadStop.OVER_LIMIT
    assert total == 10
    assert sink == [b"a" * 5]


def test_stream_bounded_completes_when_the_stream_ends():
    sink: list[bytes] = []
    stream = _FixedStream([b"abc", b""])

    total, stop = exec_module.stream_bounded(stream, 100, exec_module.Deadline(5.0), sink.append)

    assert stop is exec_module.ReadStop.COMPLETE
    assert total == 3
    assert sink == [b"abc"]


def test_read_bounded_joins_every_piece():
    stream = _FixedStream([b"ab", b"cd", b""])

    raw, stop = exec_module.read_bounded(stream, 100, exec_module.Deadline(5.0))

    assert raw == b"abcd"
    assert stop is exec_module.ReadStop.COMPLETE


# ---------------------------------------------------------------------------
# Real-socket tests: the overall deadline actually bounds a stalled peer, and
# the CPython-internal attribute chain _underlying_socket() relies on to
# shrink the socket timeout as the deadline runs out. Both bind to
# 127.0.0.1 on an ephemeral port; neither touches a real editor.
# ---------------------------------------------------------------------------


class _StallingHandler(http.server.BaseHTTPRequestHandler):
    """Answers with a partial body claiming a large Content-Length, then
    never sends the rest - the shape a peer trickling data would produce,
    which urllib's per-socket-operation timeout alone would not catch."""

    def log_message(self, format, *args):  # noqa: A002 - matches BaseHTTPRequestHandler's signature
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", "999999")
        self.end_headers()
        self.wfile.write(b"{")
        try:
            self.wfile.flush()
        except OSError:
            pass
        # Stall well past every deadline this test uses. The handler thread
        # is daemonic and this test never joins it: once send_request() on
        # the client side returns (bounded by its own deadline), the test is
        # done regardless of what this thread is still doing.
        time.sleep(6.0)


def test_send_request_gives_up_within_a_few_seconds_of_a_stalled_deadline(monkeypatch):
    # The deadline is enforced partly by shrinking the socket
    # timeout as it runs out, a best-effort mechanism this
    # test pins from the outside: a peer that answers partially and then
    # never continues must not hold this tool anywhere near its declared
    # per-request timeout (130s for a command), even if the internal shrink
    # were to silently stop working.
    server = http.server.HTTPServer(("127.0.0.1", 0), _StallingHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.handle_request, daemon=True)
    thread.start()
    monkeypatch.setattr(exec_module, "EXEC_HOST", "127.0.0.1")

    endpoint = exec_module.VerifiedEndpoint(port=port, auth_required=False)
    prepared = exec_module.PreparedRequest(
        path=exec_module.PATH_COMMANDS,
        body=b'{"Command": "UAIP.Core.HealthCheck", "Params": {}}',
        timeout=1.5,
        success_key=exec_module.RESPONSE_KEY_SUCCESS,
        payload={},
    )
    out = exec_module.Output(None)

    started = time.monotonic()
    outcome = exec_module.send_request(out, Path("."), endpoint, prepared)
    elapsed = time.monotonic() - started
    server.server_close()

    assert outcome.client_timed_out is True
    # Generous margin over the 1.5s deadline for a loaded test machine, but
    # nowhere near the 130s COMMAND_TIMEOUT_SECONDS a broken shrink would
    # silently fall back to.
    assert elapsed < 10.0


class _EchoHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        body = b'{"Success": true}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def test_tighten_socket_timeout_reaches_the_real_socket_through_urllibs_wrappers():
    # Pins the CPython-internal attribute chain _underlying_socket() depends
    # on (response -> fp -> raw -> _sock). If a future Python version renames
    # or restructures any layer, this test fails visibly instead of the
    # deadline silently degrading to "no shrink, keep the original timeout"
    # (see _underlying_socket()'s own docstring: every step is optional).
    server = http.server.HTTPServer(("127.0.0.1", 0), _EchoHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        request = urllib.request.Request(f"http://127.0.0.1:{port}/uaip/commands", method="POST")
        request.data = b"{}"
        request.add_unredirected_header("Content-Type", "application/json")
        with uaip_validation.open_local(request, 5.0) as response:
            sock = exec_module._underlying_socket(response)
            assert sock is not None

            deadline = exec_module.Deadline(1.25)
            exec_module._tighten_socket_timeout(response, deadline)

            assert sock.gettimeout() == pytest.approx(1.25, abs=0.2)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


# ---------------------------------------------------------------------------
# decode_response() / outcome_from_body(): body interpretation and the
# deadline/over-limit wrapping that keeps a truncated body from looking
# complete.
# ---------------------------------------------------------------------------


def test_decode_response_wraps_a_non_json_body():
    out = exec_module.Output(None)

    result, interpretable = exec_module.decode_response(out, b"not json at all")

    assert interpretable is False
    assert "not valid JSON" in result["error"]


def test_decode_response_wraps_a_json_value_that_is_not_an_object():
    out = exec_module.Output(None)

    result, interpretable = exec_module.decode_response(out, b"[1, 2, 3]")

    assert interpretable is False


def test_decode_response_accepts_a_json_object():
    out = exec_module.Output(None)

    result, interpretable = exec_module.decode_response(out, b'{"Success": true}')

    assert interpretable is True
    assert result == {"Success": True}


def test_outcome_from_body_reports_a_deadline_stop_as_a_client_timeout():
    outcome = exec_module.outcome_from_body(
        exec_module.Output(None), 200, b"", "", exec_module.ReadStop.DEADLINE, 3.0
    )

    assert outcome.client_timed_out is True
    assert outcome.interpretable is False


def test_outcome_from_body_reports_an_over_limit_body_without_parsing_it():
    huge = b"x" * (exec_module.MAX_RESPONSE_BODY_BYTES + 1)

    outcome = exec_module.outcome_from_body(exec_module.Output(None), 200, huge, "")

    assert outcome.body_over_limit is True
    assert outcome.interpretable is False


# ---------------------------------------------------------------------------
# classify_verdict(): every row of the exit-code table,
# in the order the classifier itself checks them.
# ---------------------------------------------------------------------------


_VERDICT_TABLE = [
    pytest.param({"client_timed_out": True}, exec_module.EXIT_TIMED_OUT, exec_module.REASON_CLIENT_TIMEOUT, id="client_timeout"),
    pytest.param(
        {"status": 408, "result": {"ErrorCode": "ExecutionFailed"}},
        exec_module.EXIT_TIMED_OUT,
        exec_module.REASON_HTTP_TIMEOUT,
        id="http_408_overrides_error_code_execution_failed",
    ),
    pytest.param(
        {"status": 200, "result": {"ErrorCode": "Timeout"}},
        exec_module.EXIT_TIMED_OUT,
        exec_module.REASON_ERROR_CODE_TIMEOUT,
        id="error_code_timeout",
    ),
    pytest.param(
        {"status": 403, "result": {"ErrorCode": "Forbidden"}},
        exec_module.EXIT_NOT_CONNECTED,
        exec_module.REASON_LOOPBACK_REFUSED,
        id="error_code_forbidden_is_loopback_refused",
    ),
    pytest.param(
        {"status": 403, "result": {"ErrorCode": "PolicyViolation"}},
        exec_module.EXIT_REQUEST_FAILED,
        exec_module.REASON_ERROR_CODE,
        id="403_policy_violation_is_failure_not_not_connected",
    ),
    pytest.param(
        {"status": 403, "result": {"ErrorCode": "CapabilityNotAvailable"}},
        exec_module.EXIT_REQUEST_FAILED,
        exec_module.REASON_ERROR_CODE,
        id="error_code_capability_not_available_is_failure",
    ),
    pytest.param(
        {"status": 429, "result": {"ErrorCode": "TooManyRequests"}},
        exec_module.EXIT_REQUEST_FAILED,
        exec_module.REASON_ERROR_CODE,
        id="error_code_too_many_requests_is_failure",
    ),
    pytest.param(
        {"status": 403, "result": {}},
        exec_module.EXIT_NOT_CONNECTED,
        exec_module.REASON_FORBIDDEN,
        id="403_without_a_uaip_error_shape",
    ),
    pytest.param(
        {"status": 401, "result": {}},
        exec_module.EXIT_NOT_CONNECTED,
        exec_module.REASON_UNAUTHORIZED,
        id="401_without_a_uaip_error_shape",
    ),
    pytest.param(
        {"status": 0, "connection_refused": True},
        exec_module.EXIT_NOT_CONNECTED,
        exec_module.REASON_CONNECTION_REFUSED,
        id="no_status_line_connection_refused",
    ),
    pytest.param(
        {"status": 0, "connection_refused": False},
        exec_module.EXIT_UNINTERPRETABLE,
        exec_module.REASON_TRANSPORT_FAILURE,
        id="no_status_line_other_transport_failure",
    ),
    pytest.param(
        {"status": 200, "body_over_limit": True},
        exec_module.EXIT_UNINTERPRETABLE,
        exec_module.REASON_BODY_OVER_LIMIT,
        id="body_over_limit",
    ),
    pytest.param(
        {"status": 200, "interpretable": False, "result": {"error": "x"}},
        exec_module.EXIT_UNINTERPRETABLE,
        exec_module.REASON_UNINTERPRETABLE,
        id="not_interpretable",
    ),
    pytest.param(
        {"status": 200, "result": {exec_module.RESPONSE_KEY_SUCCESS: True}},
        exec_module.EXIT_SUCCESS,
        exec_module.REASON_SUCCEEDED,
        id="success",
    ),
    pytest.param(
        {"status": 500, "result": {exec_module.RESPONSE_KEY_SUCCESS: True}},
        exec_module.EXIT_UNINTERPRETABLE,
        exec_module.REASON_UNINTERPRETABLE,
        id="success_true_but_status_not_2xx_is_ambiguous",
    ),
    pytest.param(
        {"status": 200, "result": {exec_module.RESPONSE_KEY_SUCCESS: False}},
        exec_module.EXIT_REQUEST_FAILED,
        exec_module.REASON_FAILED,
        id="failure",
    ),
    pytest.param(
        {"status": 200, "result": {}},
        exec_module.EXIT_UNINTERPRETABLE,
        exec_module.REASON_UNINTERPRETABLE,
        id="success_key_missing",
    ),
    pytest.param(
        {"status": 200, "result": {exec_module.RESPONSE_KEY_SUCCESS: "true"}},
        exec_module.EXIT_UNINTERPRETABLE,
        exec_module.REASON_UNINTERPRETABLE,
        id="success_key_wrong_type",
    ),
]


@pytest.mark.parametrize("overrides, expected_exit, expected_reason", _VERDICT_TABLE)
def test_classify_verdict_exit_code_table(overrides, expected_exit, expected_reason):
    verdict = exec_module.classify_verdict(_outcome(**overrides), exec_module.RESPONSE_KEY_SUCCESS)

    assert verdict.exit_code == expected_exit
    assert verdict.reason == expected_reason


def test_classify_outcome_is_the_thin_exit_code_only_wrapper():
    outcome = _outcome(status=200, result={exec_module.RESPONSE_KEY_SUCCESS: True})

    assert exec_module.classify_outcome(outcome, exec_module.RESPONSE_KEY_SUCCESS) == exec_module.EXIT_SUCCESS


# ---------------------------------------------------------------------------
# classify_scenario_verdict(): the three rules on top of a command's
# (Status TimedOut first, StepResults shape, step-count shortfall).
# ---------------------------------------------------------------------------


def test_classify_scenario_verdict_status_timed_out_overrides_all_steps_succeeded():
    outcome = _outcome(
        status=200,
        result={
            exec_module.RESPONSE_KEY_STATUS: exec_module.SCENARIO_STATUS_TIMED_OUT,
            exec_module.RESPONSE_KEY_ALL_STEPS_SUCCEEDED: True,
            exec_module.RESPONSE_KEY_STEP_RESULTS: [],
        },
    )

    verdict = exec_module.classify_scenario_verdict(outcome, submitted_steps=3)

    assert verdict.exit_code == exec_module.EXIT_TIMED_OUT
    assert verdict.reason == exec_module.REASON_SCENARIO_TIMED_OUT


def test_classify_scenario_verdict_error_code_timeout():
    outcome = _outcome(status=200, result={exec_module.RESPONSE_KEY_ERROR_CODE: "Timeout"})

    verdict = exec_module.classify_scenario_verdict(outcome, submitted_steps=3)

    assert verdict.exit_code == exec_module.EXIT_TIMED_OUT
    assert verdict.reason == exec_module.REASON_ERROR_CODE_TIMEOUT


def test_classify_scenario_verdict_http_408_keeps_the_common_timeout_meaning():
    outcome = _outcome(status=408, result={exec_module.RESPONSE_KEY_ERROR_CODE: "ExecutionFailed"})

    verdict = exec_module.classify_scenario_verdict(outcome, submitted_steps=1)

    assert verdict.exit_code == exec_module.EXIT_TIMED_OUT
    assert verdict.reason == exec_module.REASON_HTTP_TIMEOUT


def test_classify_scenario_verdict_client_timeout_short_circuits():
    outcome = _outcome(client_timed_out=True)

    verdict = exec_module.classify_scenario_verdict(outcome, submitted_steps=1)

    assert verdict.exit_code == exec_module.EXIT_TIMED_OUT
    assert verdict.reason == exec_module.REASON_CLIENT_TIMEOUT


def test_classify_scenario_verdict_rejects_step_results_of_the_wrong_type():
    outcome = _outcome(
        status=200,
        result={exec_module.RESPONSE_KEY_ALL_STEPS_SUCCEEDED: True, exec_module.RESPONSE_KEY_STEP_RESULTS: "nope"},
    )

    verdict = exec_module.classify_scenario_verdict(outcome, submitted_steps=1)

    assert verdict.exit_code == exec_module.EXIT_UNINTERPRETABLE


def test_classify_scenario_verdict_rejects_step_results_with_a_non_object_entry():
    outcome = _outcome(
        status=200,
        result={
            exec_module.RESPONSE_KEY_ALL_STEPS_SUCCEEDED: True,
            exec_module.RESPONSE_KEY_STEP_RESULTS: [{"Success": True}, "nope"],
        },
    )

    verdict = exec_module.classify_scenario_verdict(outcome, submitted_steps=2)

    assert verdict.exit_code == exec_module.EXIT_UNINTERPRETABLE


def test_classify_scenario_verdict_step_shortfall_without_a_failed_step_is_timed_out():
    outcome = _outcome(
        status=200,
        result={
            exec_module.RESPONSE_KEY_ALL_STEPS_SUCCEEDED: True,
            exec_module.RESPONSE_KEY_STEP_RESULTS: [{"Success": True}, {"Success": True}],
        },
    )

    verdict = exec_module.classify_scenario_verdict(outcome, submitted_steps=5)

    assert verdict.exit_code == exec_module.EXIT_TIMED_OUT
    assert verdict.reason == exec_module.REASON_STEP_SHORTFALL
    assert verdict.reported_steps == 2
    assert verdict.submitted_steps == 5


def test_classify_scenario_verdict_step_shortfall_with_a_failed_step_is_not_timed_out():
    outcome = _outcome(
        status=200,
        result={
            exec_module.RESPONSE_KEY_ALL_STEPS_SUCCEEDED: False,
            exec_module.RESPONSE_KEY_STEP_RESULTS: [{"Success": True}, {"Success": False}],
        },
    )

    verdict = exec_module.classify_scenario_verdict(outcome, submitted_steps=5)

    assert verdict.exit_code == exec_module.EXIT_REQUEST_FAILED
    assert verdict.reason == exec_module.REASON_FAILED


def test_classify_scenario_verdict_shortfall_rule_is_skipped_when_submitted_count_is_unknown():
    outcome = _outcome(
        status=200,
        result={
            exec_module.RESPONSE_KEY_ALL_STEPS_SUCCEEDED: True,
            exec_module.RESPONSE_KEY_STEP_RESULTS: [{"Success": True}],
        },
    )

    verdict = exec_module.classify_scenario_verdict(outcome, submitted_steps=None)

    assert verdict.exit_code == exec_module.EXIT_SUCCESS


def test_classify_scenario_verdict_matching_step_count_succeeds():
    outcome = _outcome(
        status=200,
        result={
            exec_module.RESPONSE_KEY_ALL_STEPS_SUCCEEDED: True,
            exec_module.RESPONSE_KEY_STEP_RESULTS: [{"Success": True}, {"Success": True}],
        },
    )

    verdict = exec_module.classify_scenario_verdict(outcome, submitted_steps=2)

    assert verdict.exit_code == exec_module.EXIT_SUCCESS
    assert verdict.reason == exec_module.REASON_SUCCEEDED


# ---------------------------------------------------------------------------
# is_scenario() / submitted_step_count() / classify_request() /
# combine_exit_code().
# ---------------------------------------------------------------------------


def test_is_scenario_true_for_scenario_requests():
    assert exec_module.is_scenario(_scenario_prepared(step_count=1)) is True


def test_is_scenario_false_for_command_requests():
    assert exec_module.is_scenario(_command_prepared()) is False


def test_submitted_step_count_counts_the_steps_list():
    assert exec_module.submitted_step_count(_scenario_prepared(step_count=3)) == 3


def test_submitted_step_count_is_none_when_steps_is_not_a_list():
    assert exec_module.submitted_step_count(_scenario_prepared(step_count=None)) is None


def test_classify_request_routes_scenarios_to_the_scenario_rules():
    prepared = _scenario_prepared(step_count=5)
    outcome = _outcome(
        status=200,
        result={
            exec_module.RESPONSE_KEY_ALL_STEPS_SUCCEEDED: True,
            exec_module.RESPONSE_KEY_STEP_RESULTS: [{"Success": True}],
        },
    )

    verdict = exec_module.classify_request(outcome, prepared)

    assert verdict.exit_code == exec_module.EXIT_TIMED_OUT
    assert verdict.reason == exec_module.REASON_STEP_SHORTFALL


def test_classify_request_routes_commands_to_the_common_rules():
    prepared = _command_prepared()
    outcome = _outcome(status=200, result={exec_module.RESPONSE_KEY_SUCCESS: True})

    verdict = exec_module.classify_request(outcome, prepared)

    assert verdict.exit_code == exec_module.EXIT_SUCCESS


@pytest.mark.parametrize(
    "starting_code, missing, expected",
    [
        (exec_module.EXIT_SUCCESS, ["id-1"], exec_module.EXIT_ARTIFACTS_INCOMPLETE),
        (exec_module.EXIT_SUCCESS, [], exec_module.EXIT_SUCCESS),
        (exec_module.EXIT_REQUEST_FAILED, ["id-1"], exec_module.EXIT_REQUEST_FAILED),
        (exec_module.EXIT_TIMED_OUT, ["id-1"], exec_module.EXIT_TIMED_OUT),
        (exec_module.EXIT_UNINTERPRETABLE, ["id-1"], exec_module.EXIT_UNINTERPRETABLE),
    ],
)
def test_combine_exit_code(starting_code, missing, expected):
    assert exec_module.combine_exit_code(starting_code, missing) == expected


# ---------------------------------------------------------------------------
# artifact_targets() / artifact_url() / response_session_id(): what gets
# fetched, and the SessionId-bearing URL it is fetched with.
# ---------------------------------------------------------------------------


def test_artifact_targets_command_reads_pascal_case_and_legacy_fields():
    prepared = _command_prepared()
    result = {
        "Artifacts": [
            {"ArtifactId": "id-1", "Type": "Log", "FilePath": "a.log"},
            {"artifactId": "id-2", "type": "Image", "filename": "b.png"},
            {"Type": "Json"},  # missing id -> kept as a target with an empty id
            "not-a-dict",
        ]
    }

    targets = exec_module.artifact_targets(prepared, result)

    assert targets[0] == exec_module.ArtifactTarget("id-1", "Log", "a.log")
    assert targets[1] == exec_module.ArtifactTarget("id-2", "Image", "b.png")
    assert targets[2] == exec_module.ArtifactTarget("", "Json", "")
    assert targets[3] == exec_module.ArtifactTarget("")


def test_artifact_targets_falls_back_to_the_legacy_lowercase_artifacts_key():
    prepared = _command_prepared()
    result = {"artifacts": [{"ArtifactId": "id-1"}]}

    assert exec_module.artifact_targets(prepared, result) == [exec_module.ArtifactTarget("id-1")]


def test_artifact_targets_scenario_deduplicates_identifiers_and_keeps_empty_entries():
    prepared = _scenario_prepared(step_count=2)
    result = {"ArtifactIds": ["id-1", "id-1", "", 42, "id-2"]}

    targets = exec_module.artifact_targets(prepared, result)

    assert [target.artifact_id for target in targets] == ["id-1", "", "", "id-2"]


def test_artifact_url_percent_encodes_the_identifier_and_session_id():
    url = exec_module.artifact_url(8765, "id with space/slash", "session id/with slash")

    parsed = urllib.parse.urlsplit(url)
    assert parsed.path.endswith("/id%20with%20space%2Fslash")
    assert urllib.parse.parse_qs(parsed.query)["SessionId"] == ["session id/with slash"]


def test_artifact_url_omits_the_query_string_without_a_session_id():
    assert "?" not in exec_module.artifact_url(8765, "id-1", None)


def test_response_session_id_accepts_a_non_empty_string():
    assert exec_module.response_session_id({"SessionId": "abc"}) == "abc"


@pytest.mark.parametrize("value", [None, "", "   ", 123])
def test_response_session_id_rejects_anything_else(value):
    assert exec_module.response_session_id({"SessionId": value}) is None


# ---------------------------------------------------------------------------
# artifact_filename() / target_filename() / _is_usable_name(): save-name
# normalisation (../, drive prefix, alternate data stream marker, reserved
# Windows device names, dot/space-only forms) and the length cap.
# ---------------------------------------------------------------------------


def test_artifact_filename_replaces_unsafe_characters():
    name = exec_module.artifact_filename("weird name!@#.png", "artifact-id")

    assert not exec_module.UNSAFE_NAME_CHARACTERS.search(name)
    assert name.endswith(".png")


@pytest.mark.parametrize("file_path", ["", ".", ".."])
def test_artifact_filename_falls_back_when_the_name_collapses_to_a_rejected_form(file_path):
    name = exec_module.artifact_filename(file_path, "abcd1234")

    assert name == f"abcd1234{exec_module.FALLBACK_NAME_SUFFIX}"


def test_artifact_filename_uses_a_fixed_stem_when_the_artifact_id_is_also_invalid():
    name = exec_module.artifact_filename("..", "")

    assert name == f"{exec_module.FALLBACK_NAME_STEM}{exec_module.FALLBACK_NAME_SUFFIX}"


def test_artifact_filename_caps_length():
    long_name = ("a" * 300) + ".png"

    name = exec_module.artifact_filename(long_name, "artifact-id")

    assert len(name) == exec_module.MAX_ARTIFACT_NAME_CHARS


def test_artifact_filename_and_resolve_save_path_contain_a_backslash_traversal_attempt(tmp_path):
    # The exact string this collapses to is platform-dependent, but what has
    # to hold on this tool set's only supported platform (Windows) is the
    # outcome: Path(...).name treats a backslash as a separator, so no path
    # separator can survive into the derived name.
    artifacts_directory = tmp_path / "artifacts"
    artifacts_directory.mkdir()
    out = exec_module.Output(None)

    name = exec_module.artifact_filename("..\\..\\evil.txt", "artifact-id")
    save_path = exec_module.resolve_save_path(out, artifacts_directory, name)

    assert save_path is not None
    assert save_path.resolve().is_relative_to(artifacts_directory.resolve())


def test_artifact_filename_strips_a_drive_prefix_since_path_name_keeps_only_the_final_component():
    name = exec_module.artifact_filename("C:\\Users\\someone\\evil.txt", "artifact-id")

    assert name == "evil.txt"


def test_artifact_filename_neutralizes_an_alternate_data_stream_marker():
    name = exec_module.artifact_filename("evil.txt::$DATA", "artifact-id")

    assert ":" not in name
    assert "$" not in name


@pytest.mark.parametrize(
    "reserved_name",
    ["CON", "con.txt", "PRN.log", "AUX", "NUL.png", "COM0.txt", "COM9", "LPT0", "LPT9.json"],
)
def test_artifact_filename_replaces_reserved_windows_device_names(reserved_name):
    name = exec_module.artifact_filename(reserved_name, "abcd1234")

    assert name == f"abcd1234{exec_module.FALLBACK_NAME_SUFFIX}"


@pytest.mark.parametrize("trailing_dot_form", ["evil.", "..."])
def test_artifact_filename_replaces_names_windows_would_silently_alter(trailing_dot_form):
    name = exec_module.artifact_filename(trailing_dot_form, "abcd1234")

    assert name == f"abcd1234{exec_module.FALLBACK_NAME_SUFFIX}"


@pytest.mark.parametrize("name", ["", ".", "..", "...", "   ", ". . ."])
def test_is_usable_name_rejects_dot_and_space_only_forms(name):
    assert exec_module._is_usable_name(name) is False


@pytest.mark.parametrize("name", ["evil.", "evil ", "evil. "])
def test_is_usable_name_rejects_a_trailing_dot_or_space(name):
    assert exec_module._is_usable_name(name) is False


def test_is_usable_name_rejects_a_reserved_stem_regardless_of_extension():
    assert exec_module._is_usable_name("com0.tar.gz") is False


def test_target_filename_uses_the_declared_file_path_when_present():
    target = exec_module.ArtifactTarget("id-1", "Log", "result.log")

    assert exec_module.target_filename(target, "text/plain") == "result.log"


def test_target_filename_falls_back_to_the_identifier_and_media_type_suffix():
    target = exec_module.ArtifactTarget("artifact-id-123", "Image")

    assert exec_module.target_filename(target, "image/png") == "artifact-id-123.png"


def test_target_filename_uses_the_generic_suffix_for_an_unknown_media_type():
    target = exec_module.ArtifactTarget("artifact-id-123")

    assert (
        exec_module.target_filename(target, "application/x-unknown")
        == f"artifact-id-123{exec_module.FALLBACK_NAME_SUFFIX}"
    )


def test_suffix_for_media_type_ignores_parameters():
    assert exec_module.suffix_for_media_type("text/plain; charset=utf-8") == ".txt"


def test_resolve_save_path_rejects_a_name_that_resolves_outside_the_directory(tmp_path, capsys):
    artifacts_directory = tmp_path / "temp"
    artifacts_directory.mkdir(parents=True)
    out = exec_module.Output(None)

    result = exec_module.resolve_save_path(out, artifacts_directory, "../escaped.txt")

    assert result is None
    assert "escaped.txt" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# candidate_names() / commit_part_file() / create_part_file() /
# write_bytes_atomically(): same-name collision handling and temporary-file
# cleanup on every failure path.
# ---------------------------------------------------------------------------


def test_commit_part_file_prefixes_with_the_seed_when_the_name_is_taken(tmp_path):
    directory = tmp_path / "temp"
    directory.mkdir()
    (directory / "artifact.txt").write_bytes(b"existing")
    out = exec_module.Output(None)
    part_path = _make_part_file(directory, b"new data")

    final_path = exec_module.commit_part_file(out, part_path, directory, "artifact.txt", "abcd1234-long-id")

    assert final_path == directory / "abcd1234-artifact.txt"
    assert final_path.read_bytes() == b"new data"
    assert (directory / "artifact.txt").read_bytes() == b"existing"


def test_commit_part_file_adds_a_counter_when_the_prefixed_name_is_also_taken(tmp_path):
    directory = tmp_path / "temp"
    directory.mkdir()
    (directory / "artifact.txt").write_bytes(b"one")
    (directory / "abcd1234-artifact.txt").write_bytes(b"two")
    out = exec_module.Output(None)
    part_path = _make_part_file(directory, b"three")

    final_path = exec_module.commit_part_file(out, part_path, directory, "artifact.txt", "abcd1234-long-id")

    assert final_path == directory / "abcd1234-2-artifact.txt"
    assert final_path.read_bytes() == b"three"


def test_commit_part_file_leaves_the_part_file_when_every_candidate_name_is_taken(tmp_path, capsys):
    directory = tmp_path / "temp"
    directory.mkdir()
    filename = "artifact.txt"
    seed = "abcd1234"
    for candidate in exec_module.candidate_names(filename, seed):
        (directory / candidate).write_bytes(b"taken")
    out = exec_module.Output(None)
    part_path = _make_part_file(directory, b"data")

    final_path = exec_module.commit_part_file(out, part_path, directory, filename, seed)

    assert final_path is None
    assert part_path.exists()  # left for the caller (write_bytes_atomically) to discard
    assert "free name" in capsys.readouterr().err


def test_create_part_file_returns_none_when_the_directory_does_not_exist(tmp_path):
    out = exec_module.Output(None)

    assert exec_module.create_part_file(out, tmp_path / "missing") is None


def test_write_bytes_atomically_never_overwrites_an_existing_file(tmp_path):
    directory = tmp_path / "temp"
    directory.mkdir()
    (directory / "a.txt").write_bytes(b"first")
    out = exec_module.Output(None)

    saved = exec_module.write_bytes_atomically(out, directory, "a.txt", "seed1234-x", b"second")

    assert saved is not None
    assert saved != directory / "a.txt"
    assert saved.read_bytes() == b"second"
    assert (directory / "a.txt").read_bytes() == b"first"


def test_write_bytes_atomically_discards_the_part_file_when_no_free_name_exists(tmp_path):
    directory = tmp_path / "temp"
    directory.mkdir()
    filename = "artifact.txt"
    seed = "abcd1234"
    for candidate in exec_module.candidate_names(filename, seed):
        (directory / candidate).write_bytes(b"taken")
    out = exec_module.Output(None)

    saved = exec_module.write_bytes_atomically(out, directory, filename, seed, b"new data")

    assert saved is None
    assert not any(path.name.startswith(exec_module.PART_FILE_PREFIX) for path in directory.iterdir())


# ---------------------------------------------------------------------------
# store_bytes() / save_response(): the token/raw-folder separation for text
# artifacts and the response body.
# ---------------------------------------------------------------------------


def test_store_bytes_saves_non_text_data_unmodified_even_if_it_contains_the_token(tmp_path):
    project_root = _make_project(tmp_path)
    out = exec_module.Output(VALID_TOKEN)
    folders = exec_module.SaveFolders(out, project_root)
    data = f"binary-ish payload {VALID_TOKEN} embedded".encode()

    saved = exec_module.store_bytes(out, folders, "artifact.bin", "seed", data, is_text=False)

    assert saved is not None
    assert saved.masked is False
    assert saved.path.read_bytes() == data


def test_store_bytes_saves_text_data_without_a_token_unmodified(tmp_path):
    project_root = _make_project(tmp_path)
    out = exec_module.Output(VALID_TOKEN)
    folders = exec_module.SaveFolders(out, project_root)

    saved = exec_module.store_bytes(out, folders, "log.txt", "seed", b"a plain log line", is_text=True)

    assert saved is not None
    assert saved.masked is False
    assert saved.raw_path is None


def test_store_bytes_masks_text_data_containing_the_token_and_keeps_the_original_in_raw(tmp_path):
    project_root = _make_project(tmp_path)
    out = exec_module.Output(VALID_TOKEN)
    folders = exec_module.SaveFolders(out, project_root)
    data = f"Authorization: Bearer {VALID_TOKEN}".encode()

    saved = exec_module.store_bytes(out, folders, "log.txt", "seed", data, is_text=True)

    assert saved is not None
    assert saved.masked is True
    assert VALID_TOKEN not in saved.path.read_text(encoding="utf-8")
    assert saved.raw_path is not None
    assert VALID_TOKEN in saved.raw_path.read_text(encoding="utf-8")


def test_store_bytes_still_reports_saved_when_the_raw_folder_cannot_be_prepared(tmp_path):
    project_root = _make_project(tmp_path)
    # Pre-create "raw" as a plain file so SaveFolders.raw()'s mkdir() fails
    # and prepare_save_directory() returns None - the "original could not be
    # kept" branch.
    (project_root / "Saved" / "UAIP" / "raw").write_text("not a directory", encoding="utf-8")
    out = exec_module.Output(VALID_TOKEN)
    folders = exec_module.SaveFolders(out, project_root)
    data = f"token value {VALID_TOKEN}".encode()

    saved = exec_module.store_bytes(out, folders, "log.txt", "seed", data, is_text=True)

    assert saved is not None
    assert saved.masked is True
    assert saved.raw_path is None
    assert VALID_TOKEN not in saved.path.read_text(encoding="utf-8")


def test_save_response_returns_none_when_the_body_was_not_fully_read(tmp_path):
    project_root = _make_project(tmp_path)
    out = exec_module.Output(None)
    folders = exec_module.SaveFolders(out, project_root)

    assert exec_module.save_response(out, folders, _outcome(raw_body=b"")) is None


def test_save_response_saves_the_full_body_under_a_timestamped_name(tmp_path):
    project_root = _make_project(tmp_path)
    out = exec_module.Output(None)
    folders = exec_module.SaveFolders(out, project_root)

    saved = exec_module.save_response(out, folders, _outcome(raw_body=b'{"Success": true}'))

    assert saved is not None
    assert saved.path.name.endswith(exec_module.RESPONSE_FILE_SUFFIX)
    assert saved.path.read_bytes() == b'{"Success": true}'


# ---------------------------------------------------------------------------
# finalize_download(): the same token/raw separation, but reading a
# completed download back from disk rather than an in-memory body.
# ---------------------------------------------------------------------------


def test_finalize_download_moves_non_text_artifacts_without_scanning_them(tmp_path):
    project_root = _make_project(tmp_path)
    temp_directory = project_root / "Saved" / "UAIP" / "temp"
    temp_directory.mkdir(parents=True)
    out = exec_module.Output(VALID_TOKEN)
    folders = exec_module.SaveFolders(out, project_root)
    part_path = _make_part_file(temp_directory, f"binary with {VALID_TOKEN} inside".encode())
    download = exec_module.DownloadResult(part_path=part_path, content_type="image/png", size=part_path.stat().st_size)

    saved, preview = exec_module.finalize_download(out, folders, temp_directory, download, "picture.png", "artifact-1")

    assert saved is not None
    assert saved.masked is False
    assert preview is None


def test_finalize_download_separates_a_text_artifact_containing_the_token(tmp_path):
    project_root = _make_project(tmp_path)
    temp_directory = project_root / "Saved" / "UAIP" / "temp"
    temp_directory.mkdir(parents=True)
    out = exec_module.Output(VALID_TOKEN)
    folders = exec_module.SaveFolders(out, project_root)
    part_path = _make_part_file(temp_directory, f"log line with {VALID_TOKEN} inside".encode())
    download = exec_module.DownloadResult(part_path=part_path, content_type="text/plain", size=part_path.stat().st_size)

    saved, preview = exec_module.finalize_download(out, folders, temp_directory, download, "result.log", "artifact-1")

    assert saved is not None
    assert saved.masked is True
    assert VALID_TOKEN not in saved.path.read_bytes().decode()
    assert saved.raw_path is not None
    assert VALID_TOKEN.encode() in saved.raw_path.read_bytes()
    assert not part_path.exists()
    assert preview is not None
    assert VALID_TOKEN.encode() not in preview


def test_finalize_download_returns_nothing_when_there_is_no_completed_download(tmp_path):
    project_root = _make_project(tmp_path)
    out = exec_module.Output(None)
    folders = exec_module.SaveFolders(out, project_root)

    saved, preview = exec_module.finalize_download(
        out, folders, project_root / "Saved" / "UAIP" / "temp", exec_module.DownloadResult(None, failure="x"), "n", "id"
    )

    assert saved is None
    assert preview is None


# ---------------------------------------------------------------------------
# download_artifact(): real 127.0.0.1 servers for the SessionId query
# parameter, the declared-Content-Length refusal, the over-limit stream
# cutoff, and the budget/deadline short-circuits that never touch the
# network at all.
# ---------------------------------------------------------------------------


def _serve_get_once(status: int, body: bytes, headers: dict[str, str]):
    """Start a background HTTPServer bound to 127.0.0.1 that answers exactly
    one GET with a fixed response. Returns (server, port, captured, thread);
    the caller must thread.join() before reading `captured` and call
    server.server_close() once done."""
    captured: dict[str, object] = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            pass

        def do_GET(self):
            captured["path"] = self.path
            self.send_response(status)
            for key, value in headers.items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.handle_request, daemon=True)
    thread.start()
    return server, server.server_address[1], captured, thread


def test_download_artifact_saves_the_body_and_sends_the_session_id(tmp_path, monkeypatch):
    project_root = _make_project(tmp_path)
    temp_directory = project_root / "Saved" / "UAIP" / "temp"
    temp_directory.mkdir(parents=True)
    body = b"artifact bytes"
    server, port, captured, thread = _serve_get_once(
        200, body, {"Content-Type": "text/plain", "Content-Length": str(len(body))}
    )
    monkeypatch.setattr(exec_module, "EXEC_HOST", "127.0.0.1")
    endpoint = exec_module.VerifiedEndpoint(port=port, auth_required=False)
    budget = exec_module.ArtifactBudget(
        remaining_bytes=exec_module.MAX_TOTAL_ARTIFACT_BYTES, deadline=exec_module.Deadline(10.0)
    )
    out = exec_module.Output(None)

    result = exec_module.download_artifact(out, project_root, endpoint, temp_directory, "artifact-1", "session-1", budget)
    thread.join(timeout=5)
    server.server_close()

    assert result.part_path is not None
    assert result.part_path.read_bytes() == body
    assert result.content_type == "text/plain"
    assert result.size == len(body)
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(captured["path"]).query)
    assert query["SessionId"] == ["session-1"]
    result.part_path.unlink()


def test_download_artifact_refuses_a_declared_length_over_the_limit_without_reading_the_body(tmp_path, monkeypatch):
    project_root = _make_project(tmp_path)
    temp_directory = project_root / "Saved" / "UAIP" / "temp"
    temp_directory.mkdir(parents=True)
    server, port, _captured, thread = _serve_get_once(
        200, b"x" * 10, {"Content-Type": "application/octet-stream", "Content-Length": "999999999"}
    )
    monkeypatch.setattr(exec_module, "EXEC_HOST", "127.0.0.1")
    endpoint = exec_module.VerifiedEndpoint(port=port, auth_required=False)
    budget = exec_module.ArtifactBudget(remaining_bytes=1000, deadline=exec_module.Deadline(10.0))
    out = exec_module.Output(None)

    result = exec_module.download_artifact(out, project_root, endpoint, temp_directory, "artifact-1", None, budget)
    thread.join(timeout=5)
    server.server_close()

    assert result.part_path is None
    assert "limit" in result.failure
    assert list(temp_directory.iterdir()) == []


def test_download_artifact_discards_the_part_file_when_the_streamed_body_exceeds_the_limit(tmp_path, monkeypatch):
    project_root = _make_project(tmp_path)
    temp_directory = project_root / "Saved" / "UAIP" / "temp"
    temp_directory.mkdir(parents=True)
    body = b"x" * 5000
    # No Content-Length: the over-limit branch is hit while streaming rather
    # than refused up front from a declared length.
    server, port, _captured, thread = _serve_get_once(200, body, {"Content-Type": "application/octet-stream"})
    monkeypatch.setattr(exec_module, "EXEC_HOST", "127.0.0.1")
    endpoint = exec_module.VerifiedEndpoint(port=port, auth_required=False)
    budget = exec_module.ArtifactBudget(remaining_bytes=1000, deadline=exec_module.Deadline(10.0))
    out = exec_module.Output(None)

    result = exec_module.download_artifact(out, project_root, endpoint, temp_directory, "artifact-1", None, budget)
    thread.join(timeout=5)
    server.server_close()

    assert result.part_path is None
    assert "larger than" in result.failure
    assert not any(path.name.startswith(exec_module.PART_FILE_PREFIX) for path in temp_directory.iterdir())


def test_download_artifact_refuses_when_the_all_artifacts_deadline_has_expired(tmp_path):
    project_root = _make_project(tmp_path)
    temp_directory = project_root / "Saved" / "UAIP" / "temp"
    temp_directory.mkdir(parents=True)
    endpoint = exec_module.VerifiedEndpoint(port=1, auth_required=False)  # never dialled
    budget = exec_module.ArtifactBudget(remaining_bytes=1000, deadline=exec_module.Deadline(-1.0))
    out = exec_module.Output(None)

    result = exec_module.download_artifact(out, project_root, endpoint, temp_directory, "artifact-1", None, budget)

    assert result.part_path is None
    assert "budget for all artifacts" in result.failure


def test_download_artifact_refuses_when_the_total_byte_budget_is_exhausted(tmp_path):
    project_root = _make_project(tmp_path)
    temp_directory = project_root / "Saved" / "UAIP" / "temp"
    temp_directory.mkdir(parents=True)
    endpoint = exec_module.VerifiedEndpoint(port=1, auth_required=False)
    budget = exec_module.ArtifactBudget(remaining_bytes=0, deadline=exec_module.Deadline(10.0))
    out = exec_module.Output(None)

    result = exec_module.download_artifact(out, project_root, endpoint, temp_directory, "artifact-1", None, budget)

    assert result.part_path is None
    assert "byte total" in result.failure


def test_max_artifact_bytes_matches_the_editors_own_ceiling():
    # Raised from 64 MiB to the editor's own 100 MiB ceiling so a
    # normal artifact within that limit is never reported as missing.
    assert exec_module.MAX_ARTIFACT_BYTES == 100 * 1024 * 1024


# ---------------------------------------------------------------------------
# collect_artifacts(): reverification before fetching, the MAX_ARTIFACT_COUNT
# truncation, and the "nothing to fetch" short-circuits.
# ---------------------------------------------------------------------------


def test_collect_artifacts_returns_nothing_when_the_response_is_not_interpretable(tmp_path):
    project_root = _make_project(tmp_path)
    out = exec_module.Output(None)
    folders = exec_module.SaveFolders(out, project_root)
    endpoint = exec_module.VerifiedEndpoint(port=8765, auth_required=False)

    missing = exec_module.collect_artifacts(
        out, project_root, endpoint, folders, _command_prepared(), _outcome(interpretable=False)
    )

    assert missing == []


def test_collect_artifacts_returns_missing_labels_when_reverification_fails(tmp_path, monkeypatch):
    project_root = _make_project(tmp_path)
    out = exec_module.Output(None)
    folders = exec_module.SaveFolders(out, project_root)
    outcome = _outcome(
        status=200,
        result={
            exec_module.RESPONSE_KEY_SUCCESS: True,
            exec_module.RESPONSE_KEY_SESSION_ID: "s1",
            "Artifacts": [{"ArtifactId": "id-1", "FilePath": "a.log"}],
        },
    )
    endpoint = exec_module.VerifiedEndpoint(port=8765, auth_required=False)
    monkeypatch.setattr(exec_module, "reverify_endpoint", lambda out, project_root, endpoint: None)

    missing = exec_module.collect_artifacts(out, project_root, endpoint, folders, _command_prepared(), outcome)

    assert missing == ["id-1"]


def test_collect_artifacts_truncates_at_the_artifact_count_ceiling(tmp_path, monkeypatch):
    project_root = _make_project(tmp_path)
    out = exec_module.Output(None)
    folders = exec_module.SaveFolders(out, project_root)
    listed = [{"ArtifactId": f"id-{i}", "FilePath": f"a{i}.log"} for i in range(exec_module.MAX_ARTIFACT_COUNT + 5)]
    outcome = _outcome(
        status=200,
        result={
            exec_module.RESPONSE_KEY_SUCCESS: True,
            exec_module.RESPONSE_KEY_SESSION_ID: "s1",
            "Artifacts": listed,
        },
    )
    endpoint = exec_module.VerifiedEndpoint(port=8765, auth_required=False)
    monkeypatch.setattr(exec_module, "reverify_endpoint", lambda out, project_root, endpoint: endpoint)
    monkeypatch.setattr(exec_module, "report_artifacts", lambda *args, **kwargs: [])

    missing = exec_module.collect_artifacts(out, project_root, endpoint, folders, _command_prepared(), outcome)

    assert len(missing) == 5  # only the artifacts past MAX_ARTIFACT_COUNT are reported missing


# ---------------------------------------------------------------------------
# is_terminal_command() and collect_artifacts()'s exception: a
# successful ShutdownEditor/RestartEditor is not followed by an artifact
# fetch attempt, because the editor that would serve it is gone (or about to
# be replaced) by the time the fetch would run.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "command",
    [
        "UAIP.Editor.Workspace.ShutdownEditor",
        "uaip.editor.workspace.shutdowneditor",
        "UAIP.Editor.Workspace.RestartEditor",
        "UAIP.EDITOR.WORKSPACE.RESTARTEDITOR",
    ],
)
def test_is_terminal_command_matches_known_terminal_commands_case_insensitively(command):
    assert exec_module.is_terminal_command(_command_prepared(command)) is True


@pytest.mark.parametrize(
    "command",
    [
        "UAIP.Core.HealthCheck",
        "ShutdownEditor",  # the bare final component, not the full command name
        "UAIP.Editor.Workspace.ShutdownEditorNow",
    ],
)
def test_is_terminal_command_rejects_anything_else(command):
    assert exec_module.is_terminal_command(_command_prepared(command)) is False


def test_is_terminal_command_is_false_for_a_scenario_even_with_a_terminal_step():
    prepared = exec_module.PreparedRequest(
        path=exec_module.PATH_SCENARIOS,
        body=b"{}",
        timeout=exec_module.SCENARIO_TIMEOUT_SECONDS,
        success_key=exec_module.RESPONSE_KEY_ALL_STEPS_SUCCEEDED,
        payload={exec_module.REQUEST_KEY_COMMAND: "UAIP.Editor.Workspace.ShutdownEditor"},
    )

    assert exec_module.is_terminal_command(prepared) is False


def _shutdown_outcome_with_one_artifact(success: bool) -> exec_module.ResponseOutcome:
    result = {
        exec_module.RESPONSE_KEY_SUCCESS: success,
        exec_module.RESPONSE_KEY_SESSION_ID: "s1",
        "Artifacts": [{"ArtifactId": "id-1", "FilePath": "a.log"}],
    }
    if not success:
        result[exec_module.RESPONSE_KEY_ERROR_CODE] = "ExecutionFailed"

    return _outcome(status=200, result=result)


def test_collect_artifacts_skips_the_fetch_for_a_successful_shutdown_editor(tmp_path, monkeypatch):
    project_root = _make_project(tmp_path)
    out = exec_module.Output(None)
    folders = exec_module.SaveFolders(out, project_root)
    endpoint = exec_module.VerifiedEndpoint(port=8765, auth_required=False)
    prepared = _command_prepared("UAIP.Editor.Workspace.ShutdownEditor", {"SaveAll": False})

    def _fail_if_called(*_args, **_kwargs):
        raise AssertionError("reverify_endpoint must not run for a successful terminal command")

    monkeypatch.setattr(exec_module, "reverify_endpoint", _fail_if_called)

    missing = exec_module.collect_artifacts(
        out, project_root, endpoint, folders, prepared, _shutdown_outcome_with_one_artifact(success=True)
    )

    assert missing == []


def test_collect_artifacts_still_fetches_for_a_failed_shutdown_editor(tmp_path, monkeypatch):
    # A failed ShutdownEditor may not have actually torn the editor down, so
    # the normal fetch path still applies.
    project_root = _make_project(tmp_path)
    out = exec_module.Output(None)
    folders = exec_module.SaveFolders(out, project_root)
    endpoint = exec_module.VerifiedEndpoint(port=8765, auth_required=False)
    prepared = _command_prepared("UAIP.Editor.Workspace.ShutdownEditor", {"SaveAll": False})
    monkeypatch.setattr(exec_module, "reverify_endpoint", lambda out, project_root, endpoint: None)

    missing = exec_module.collect_artifacts(
        out, project_root, endpoint, folders, prepared, _shutdown_outcome_with_one_artifact(success=False)
    )

    assert missing == ["id-1"]


def test_shutdown_editor_success_yields_exit_code_0_despite_an_unfetched_artifact(tmp_path, monkeypatch):
    """In earlier versions exec.py tried to fetch ShutdownEditor's own
    artifact after the editor was already gone and reported exit code 5 for
    what was in fact a clean success."""
    project_root = _make_project(tmp_path)
    out = exec_module.Output(None)
    folders = exec_module.SaveFolders(out, project_root)
    endpoint = exec_module.VerifiedEndpoint(port=8765, auth_required=False)
    prepared = _command_prepared("UAIP.Editor.Workspace.ShutdownEditor", {"SaveAll": False})
    outcome = _shutdown_outcome_with_one_artifact(success=True)

    def _fail_if_called(*_args, **_kwargs):
        raise AssertionError("reverify_endpoint must not run for a successful terminal command")

    monkeypatch.setattr(exec_module, "reverify_endpoint", _fail_if_called)

    verdict = exec_module.classify_request(outcome, prepared)
    missing = exec_module.collect_artifacts(out, project_root, endpoint, folders, prepared, outcome)
    exit_code = exec_module.combine_exit_code(verdict.exit_code, missing)

    assert exit_code == exec_module.EXIT_SUCCESS


def test_collect_artifacts_still_fetches_for_an_ordinary_successful_command(tmp_path, monkeypatch):
    # Contrast for the shutdown/restart exception above: a command outside
    # TERMINAL_COMMAND_NAMES keeps trying to fetch its artifacts.
    project_root = _make_project(tmp_path)
    out = exec_module.Output(None)
    folders = exec_module.SaveFolders(out, project_root)
    endpoint = exec_module.VerifiedEndpoint(port=8765, auth_required=False)
    monkeypatch.setattr(exec_module, "reverify_endpoint", lambda out, project_root, endpoint: None)

    missing = exec_module.collect_artifacts(
        out, project_root, endpoint, folders, _command_prepared(), _shutdown_outcome_with_one_artifact(success=True)
    )

    assert missing == ["id-1"]


# ---------------------------------------------------------------------------
# Output: redaction, the display-cut/token-scan primitives, and the
# report-prefix-forgery guard.
# ---------------------------------------------------------------------------


def test_output_foreign_neutralizes_report_prefix_and_collapses_to_one_line():
    out = exec_module.Output(None)
    text = "[OK] fake status\ninjected\x07line"

    result = out.foreign(text, max_chars=200)

    assert "[OK]" not in result
    assert "(OK)" in result
    assert "\n" not in result
    assert "\x07" not in result


def test_output_foreign_bounds_the_field_length():
    out = exec_module.Output(None)

    safe_type = out.foreign("T" * 200, exec_module.MAX_FIELD_CHARS)

    assert len(safe_type) <= exec_module.MAX_FIELD_CHARS


def test_output_block_truncates_at_the_byte_ceiling_and_says_so():
    out = exec_module.Output(None)

    assert out.block("x" * 100, 10) is True


def test_output_block_does_not_truncate_when_within_the_ceiling():
    out = exec_module.Output(None)

    assert out.block("short", 100) is False


def test_output_contains_token_and_mask_bytes_round_trip():
    out = exec_module.Output(VALID_TOKEN)
    data = f"leaked: {VALID_TOKEN}".encode()

    assert out.contains_token(data) is True
    masked = out.mask_bytes(data)
    assert VALID_TOKEN.encode() not in masked
    assert uaip_validation.REDACTION_PLACEHOLDER.encode() in masked


def test_output_contains_token_is_false_without_a_held_token():
    assert exec_module.Output(None).contains_token(b"anything") is False


# ---------------------------------------------------------------------------
# report_result(): the JSON body excludes artifacts/step results (reported
# separately), and a scenario gets its own step-summary lines.
# ---------------------------------------------------------------------------


def test_report_result_prints_status_and_excludes_artifacts_from_the_json_body(capsys):
    out = exec_module.Output(None)
    outcome = _outcome(status=200, result={"Success": True, "Artifacts": [{"ArtifactId": "id-1"}]})

    exec_module.report_result(out, outcome, _command_prepared(), saved=None)

    printed = capsys.readouterr().out
    assert "HTTP Status: 200" in printed
    assert "Artifacts" not in printed


def test_report_result_summarizes_scenario_steps_and_excludes_step_results_from_json(capsys):
    out = exec_module.Output(None)
    outcome = _outcome(
        status=200,
        result={
            exec_module.RESPONSE_KEY_STATUS: "Completed",
            exec_module.RESPONSE_KEY_ALL_STEPS_SUCCEEDED: True,
            exec_module.RESPONSE_KEY_STEP_RESULTS: [
                {"StepName": "A", "Success": True},
                {"StepName": "B", "Success": False, "ErrorCode": "X", "ErrorMessage": "boom"},
            ],
        },
    )

    exec_module.report_result(out, outcome, _scenario_prepared(step_count=2), saved=None)

    printed = capsys.readouterr().out
    assert "[OK] Step 1" in printed
    assert "[FAILED] Step 2" in printed
    assert "StepResults" not in printed


# ---------------------------------------------------------------------------
# main(): the wiring between every piece above, with the network layer
# (select_endpoint / send_request) monkeypatched for determinism.
# ---------------------------------------------------------------------------


def test_main_returns_2_when_the_project_root_is_not_unique(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["exec.py", "UAIP.Core.HealthCheck"])

    assert exec_module.main() == exec_module.EXIT_INVALID_ARGUMENTS


def test_main_returns_2_when_input_is_rejected(tmp_path, monkeypatch):
    project_root = _make_project(tmp_path)
    monkeypatch.chdir(project_root)
    monkeypatch.setattr(sys, "argv", ["exec.py", "UAIP.Core.HealthCheck", "not json"])

    assert exec_module.main() == exec_module.EXIT_INVALID_ARGUMENTS


def test_main_returns_3_when_the_endpoint_cannot_be_selected(tmp_path, monkeypatch):
    project_root = _make_project(tmp_path)
    monkeypatch.chdir(project_root)
    monkeypatch.setattr(sys, "argv", ["exec.py", "UAIP.Core.HealthCheck"])
    monkeypatch.setattr(exec_module, "select_endpoint", lambda out, project_root, explicit_port: None)

    assert exec_module.main() == exec_module.EXIT_NOT_CONNECTED


def test_main_returns_3_when_the_credential_cannot_be_confirmed(tmp_path, monkeypatch):
    project_root = _make_project(tmp_path)
    monkeypatch.chdir(project_root)
    monkeypatch.setattr(sys, "argv", ["exec.py", "UAIP.Core.HealthCheck"])
    monkeypatch.setattr(
        exec_module,
        "select_endpoint",
        lambda out, project_root, explicit_port: exec_module.VerifiedEndpoint(port=8765, auth_required=True),
    )
    monkeypatch.setattr(exec_module, "confirm_credential", lambda out, project_root, endpoint: False)

    assert exec_module.main() == exec_module.EXIT_NOT_CONNECTED


def test_main_reports_exit_0_and_saves_the_response_on_a_successful_command(tmp_path, monkeypatch, capsys):
    project_root = _make_project(tmp_path)
    monkeypatch.chdir(project_root)
    monkeypatch.setattr(sys, "argv", ["exec.py", "UAIP.Core.HealthCheck"])
    monkeypatch.setattr(
        exec_module,
        "select_endpoint",
        lambda out, project_root, explicit_port: exec_module.VerifiedEndpoint(port=8765, auth_required=False),
    )
    monkeypatch.setattr(
        exec_module,
        "send_request",
        lambda out, project_root, endpoint, prepared: _outcome(
            status=200, result={"Success": True}, raw_body=b'{"Success": true}'
        ),
    )

    exit_code = exec_module.main()

    assert exit_code == exec_module.EXIT_SUCCESS
    saved = list((project_root / "Saved" / "UAIP" / "temp").glob("*.response.json"))
    assert len(saved) == 1
    assert "Full response saved" in capsys.readouterr().out


@pytest.mark.parametrize("is_scenario", (False, True), ids=("command", "scenario"))
@pytest.mark.parametrize(
    "status, body, expected_exit",
    (
        pytest.param(408, b"", 4, id="legacy-empty"),
        pytest.param(408, b'{"ErrorCode":"ExecutionFailed"}', 4, id="legacy-conflicting-code"),
        pytest.param(
            504,
            b'{"Success":false,"ErrorCode":"Timeout","ErrorMessage":"Check the editor state.",'
            b'"Result":{"WorkAfterTimeout":"StillRunning"},"Artifacts":[]}',
            4,
            id="timeout",
        ),
        pytest.param(504, b"", 6, id="unknown"),
    ),
)
def test_main_handles_timeout_responses_without_resending(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    is_scenario: bool,
    status: int,
    body: bytes,
    expected_exit: int,
) -> None:
    """Keep legacy timeouts distinct from an empty gateway response on both routes."""
    project_root = _make_project(tmp_path)
    monkeypatch.chdir(project_root)
    arguments = ["UAIP.Core.HealthCheck"]
    if is_scenario:
        _write_request_file(project_root, "scenario.json", '{"Steps":[{"Command":"UAIP.Core.HealthCheck"}]}')
        arguments = ["--scenario-file", "Saved/UAIP/Requests/scenario.json"]

    selected_endpoint = exec_module.VerifiedEndpoint(port=8765, auth_required=False)
    monkeypatch.setattr(exec_module, "select_endpoint", Mock(return_value=selected_endpoint))
    send_request = Mock(return_value=exec_module.outcome_from_body(exec_module.Output(None), status, body, ""))
    monkeypatch.setattr(exec_module, "send_request", send_request)

    assert exec_module.main(arguments) == expected_exit
    send_request.assert_called_once()
    assert exec_module.is_scenario(send_request.call_args.args[-1]) == is_scenario
    guidance = capsys.readouterr().err.lower()
    assert "do not resend it" in guidance
    assert "check the editor's state first" in guidance
    assert ("timed out." in guidance) == (expected_exit == 4)


def test_main_never_prints_the_token_value_anywhere(tmp_path, monkeypatch, capsys):
    project_root = _make_project(tmp_path)
    _write_token(project_root, uaip_paths.EDITOR_TOKEN_FILENAME, VALID_TOKEN)
    monkeypatch.chdir(project_root)
    monkeypatch.setattr(sys, "argv", ["exec.py", "UAIP.Core.HealthCheck"])
    monkeypatch.setattr(
        exec_module,
        "select_endpoint",
        lambda out, project_root, explicit_port: exec_module.VerifiedEndpoint(
            port=uaip_paths.DEFAULT_EDITOR_PORT, auth_required=True
        ),
    )

    captured_request = {}

    def _fake_send_request(out, project_root, endpoint, prepared):
        # confirm_credential() has already attached the header by the time
        # main() gets here; recover it the same way build_request() would, so
        # this also proves the header carried the real value, not a stub one.
        request = exec_module.build_request(
            exec_module.endpoint_url(endpoint.port, prepared.path), project_root, endpoint
        )
        captured_request["authorization"] = request.get_header("Authorization")
        body = {"Success": True, "Message": f"echoing Authorization: Bearer {VALID_TOKEN} back"}
        return _outcome(status=200, result=body, raw_body=json.dumps(body).encode("utf-8"))

    monkeypatch.setattr(exec_module, "send_request", _fake_send_request)

    exit_code = exec_module.main()
    captured = capsys.readouterr()

    assert exit_code == exec_module.EXIT_SUCCESS
    assert captured_request["authorization"] == f"Bearer {VALID_TOKEN}"
    assert VALID_TOKEN not in captured.out
    assert VALID_TOKEN not in captured.err


def test_main_never_writes_the_token_to_argv_or_the_environment(tmp_path, monkeypatch):
    project_root = _make_project(tmp_path)
    _write_token(project_root, uaip_paths.EDITOR_TOKEN_FILENAME, VALID_TOKEN)
    monkeypatch.chdir(project_root)
    monkeypatch.setattr(sys, "argv", ["exec.py", "UAIP.Core.HealthCheck"])
    monkeypatch.setattr(
        exec_module,
        "select_endpoint",
        lambda out, project_root, explicit_port: exec_module.VerifiedEndpoint(
            port=uaip_paths.DEFAULT_EDITOR_PORT, auth_required=True
        ),
    )
    monkeypatch.setattr(
        exec_module,
        "send_request",
        lambda out, project_root, endpoint, prepared: _outcome(status=200, result={"Success": True}),
    )

    exec_module.main()

    assert all(VALID_TOKEN not in arg for arg in sys.argv)
    assert all(VALID_TOKEN not in value for value in os.environ.values())


# ---------------------------------------------------------------------------
# End-to-end: a real 127.0.0.1 fake editor server for the command + artifact
# endpoints (select_endpoint/reverify_endpoint are monkeypatched to skip the
# instance-proof handshake itself, which is uaip_paths' own contract, already
# covered by test_uaip_paths.py - this test's job is exec.py's wiring around
# it: SessionId propagation, artifact save, response save, exit code).
# ---------------------------------------------------------------------------


def test_main_end_to_end_downloads_an_artifact_over_a_real_local_server(tmp_path, monkeypatch):
    project_root = _make_project(tmp_path)
    monkeypatch.chdir(project_root)
    monkeypatch.setattr(sys, "argv", ["exec.py", "UAIP.Core.HealthCheck"])
    monkeypatch.setattr(exec_module, "EXEC_HOST", "127.0.0.1")

    session_id = "session-abc"
    artifact_body = b"log body, no secret here"
    captured: dict[str, object] = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            self.rfile.read(length)
            body = json.dumps(
                {
                    "Success": True,
                    "SessionId": session_id,
                    "Artifacts": [{"ArtifactId": "artifact-1", "Type": "Log", "FilePath": "result.log"}],
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            captured["query"] = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(artifact_body)))
            self.end_headers()
            self.wfile.write(artifact_body)

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]

    monkeypatch.setattr(
        exec_module,
        "select_endpoint",
        lambda out, project_root, explicit_port: exec_module.VerifiedEndpoint(port=port, auth_required=False),
    )
    monkeypatch.setattr(
        exec_module,
        "reverify_endpoint",
        lambda out, project_root, endpoint: exec_module.VerifiedEndpoint(port=port, auth_required=False),
    )

    try:
        exit_code = exec_module.main()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    assert exit_code == exec_module.EXIT_SUCCESS
    assert captured["query"].get("SessionId") == [session_id]

    saved_artifacts = list((project_root / "Saved" / "UAIP" / "temp").glob("result.log"))
    assert len(saved_artifacts) == 1
    assert saved_artifacts[0].read_bytes() == artifact_body

    saved_responses = list((project_root / "Saved" / "UAIP" / "temp").glob("*.response.json"))
    assert len(saved_responses) == 1


# ---------------------------------------------------------------------------
# report_closing_guidance(): a light check that the exit-code-specific
# message and the missing-artifact listing are wired to the right exit codes.
# ---------------------------------------------------------------------------


def test_report_closing_guidance_explains_a_client_side_timeout(capsys):
    out = exec_module.Output(None)
    verdict = exec_module.Verdict(exec_module.EXIT_TIMED_OUT, exec_module.REASON_CLIENT_TIMEOUT)
    endpoint = exec_module.VerifiedEndpoint(port=8765, auth_required=False)

    exec_module.report_closing_guidance(out, verdict, exec_module.EXIT_TIMED_OUT, [], endpoint, _command_prepared())

    assert "Do not resend it" in capsys.readouterr().err


def test_report_closing_guidance_lists_missing_artifacts_for_exit_5(capsys):
    out = exec_module.Output(None)
    verdict = exec_module.Verdict(exec_module.EXIT_SUCCESS, exec_module.REASON_SUCCEEDED)
    endpoint = exec_module.VerifiedEndpoint(port=8765, auth_required=False)

    exec_module.report_closing_guidance(
        out, verdict, exec_module.EXIT_ARTIFACTS_INCOMPLETE, ["id-1", "id-2"], endpoint, _command_prepared()
    )

    err = capsys.readouterr().err
    assert "id-1" in err
    assert "id-2" in err


def test_report_closing_guidance_advises_against_resending_for_exit_6(capsys):
    out = exec_module.Output(None)
    verdict = exec_module.Verdict(exec_module.EXIT_UNINTERPRETABLE, exec_module.REASON_UNINTERPRETABLE)
    endpoint = exec_module.VerifiedEndpoint(port=8765, auth_required=False)

    exec_module.report_closing_guidance(
        out, verdict, exec_module.EXIT_UNINTERPRETABLE, [], endpoint, _command_prepared()
    )

    err = capsys.readouterr().err.lower()
    assert "do not" in err and "resend" in err
    assert "check the editor's state" in err


def test_report_closing_guidance_omits_the_resend_wording_for_exit_5(capsys):
    out = exec_module.Output(None)
    verdict = exec_module.Verdict(exec_module.EXIT_ARTIFACTS_INCOMPLETE, exec_module.REASON_SUCCEEDED)
    endpoint = exec_module.VerifiedEndpoint(port=8765, auth_required=False)

    exec_module.report_closing_guidance(
        out, verdict, exec_module.EXIT_ARTIFACTS_INCOMPLETE, [], endpoint, _command_prepared()
    )

    assert "resend" not in capsys.readouterr().err.lower()
