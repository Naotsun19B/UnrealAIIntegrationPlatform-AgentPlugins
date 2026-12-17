# Copyright 2026 Naotsun. Licensed under the MIT License.

"""Unit tests for uaip_launch_record.py.

Covers the fail-closed shape of read_launch_record() (missing file, oversized
file, malformed JSON, a missing or ill-typed field - each treated exactly like
no record at all rather than a partial answer), the atomic write/read
round-trip of write_launch_record(), and resolve_port()'s three-step priority
(explicit --port, then the record, then the well-known default) including the
rule that an explicit port never falls back to the record even when one
exists.

No network I/O: every fixture writes plain files under tmp_path/Saved/UAIP and
calls the module functions directly.
"""

from __future__ import annotations

import json
from pathlib import Path

import uaip_launch_record as R
import uaip_paths


def _write_record_file(project_root: Path, content: bytes) -> None:
    """Write raw bytes to the launch record's path, bypassing write_launch_record()."""
    uaip_dir = uaip_paths.uaip_dir(project_root)
    uaip_dir.mkdir(parents=True, exist_ok=True)
    (uaip_dir / R.LAUNCH_RECORD_FILENAME).write_bytes(content)


# ---------------------------------------------------------------------------
# read_launch_record() - fail-closed on anything unusable.
# ---------------------------------------------------------------------------


def test_read_launch_record_returns_none_when_the_file_is_missing(tmp_path):
    assert R.read_launch_record(tmp_path) is None


def test_read_launch_record_returns_none_for_an_oversized_file(tmp_path):
    payload = json.dumps(
        {R.LAUNCH_RECORD_KEY_PORT: 8765, R.LAUNCH_RECORD_KEY_SCENARIO_ENABLED: False}
    ).encode("utf-8")
    _write_record_file(tmp_path, payload + b" " * R.MAX_LAUNCH_RECORD_BYTES)

    assert R.read_launch_record(tmp_path) is None


def test_read_launch_record_returns_none_for_malformed_json(tmp_path):
    _write_record_file(tmp_path, b"{not json")

    assert R.read_launch_record(tmp_path) is None


def test_read_launch_record_returns_none_for_a_json_array(tmp_path):
    _write_record_file(tmp_path, b"[1, 2, 3]")

    assert R.read_launch_record(tmp_path) is None


def test_read_launch_record_returns_none_when_port_is_missing(tmp_path):
    _write_record_file(
        tmp_path, json.dumps({R.LAUNCH_RECORD_KEY_SCENARIO_ENABLED: True}).encode("utf-8")
    )

    assert R.read_launch_record(tmp_path) is None


def test_read_launch_record_returns_none_when_port_is_a_bool(tmp_path):
    # bool is a subclass of int; True must not be read as port 1.
    _write_record_file(
        tmp_path,
        json.dumps(
            {R.LAUNCH_RECORD_KEY_PORT: True, R.LAUNCH_RECORD_KEY_SCENARIO_ENABLED: False}
        ).encode("utf-8"),
    )

    assert R.read_launch_record(tmp_path) is None


def test_read_launch_record_returns_none_when_port_is_out_of_range(tmp_path):
    _write_record_file(
        tmp_path,
        json.dumps(
            {R.LAUNCH_RECORD_KEY_PORT: 70000, R.LAUNCH_RECORD_KEY_SCENARIO_ENABLED: False}
        ).encode("utf-8"),
    )

    assert R.read_launch_record(tmp_path) is None


def test_read_launch_record_returns_none_when_scenario_enabled_is_missing(tmp_path):
    _write_record_file(
        tmp_path, json.dumps({R.LAUNCH_RECORD_KEY_PORT: 8765}).encode("utf-8")
    )

    assert R.read_launch_record(tmp_path) is None


def test_read_launch_record_returns_none_when_scenario_enabled_is_not_a_bool(tmp_path):
    _write_record_file(
        tmp_path,
        json.dumps(
            {R.LAUNCH_RECORD_KEY_PORT: 8765, R.LAUNCH_RECORD_KEY_SCENARIO_ENABLED: "yes"}
        ).encode("utf-8"),
    )

    assert R.read_launch_record(tmp_path) is None


def test_read_launch_record_returns_the_record_for_a_well_formed_file(tmp_path):
    _write_record_file(
        tmp_path,
        json.dumps(
            {R.LAUNCH_RECORD_KEY_PORT: 9001, R.LAUNCH_RECORD_KEY_SCENARIO_ENABLED: True}
        ).encode("utf-8"),
    )

    record = R.read_launch_record(tmp_path)
    assert record == R.LaunchRecord(port=9001, scenario_enabled=True)


def test_read_launch_record_port_returns_none_without_a_record(tmp_path):
    assert R.read_launch_record_port(tmp_path) is None


def test_read_launch_record_port_returns_just_the_port(tmp_path):
    _write_record_file(
        tmp_path,
        json.dumps(
            {R.LAUNCH_RECORD_KEY_PORT: 9001, R.LAUNCH_RECORD_KEY_SCENARIO_ENABLED: False}
        ).encode("utf-8"),
    )

    assert R.read_launch_record_port(tmp_path) == 9001


# ---------------------------------------------------------------------------
# write_launch_record() - atomic write, round-tripped through read_launch_record().
# ---------------------------------------------------------------------------


def test_write_launch_record_round_trips(tmp_path):
    R.write_launch_record(tmp_path, 9001, True)

    record = R.read_launch_record(tmp_path)
    assert record == R.LaunchRecord(port=9001, scenario_enabled=True)


def test_write_launch_record_overwrites_a_previous_record(tmp_path):
    R.write_launch_record(tmp_path, 9001, True)
    R.write_launch_record(tmp_path, 8765, False)

    record = R.read_launch_record(tmp_path)
    assert record == R.LaunchRecord(port=8765, scenario_enabled=False)


def test_write_launch_record_creates_the_uaip_directory(tmp_path):
    assert not uaip_paths.uaip_dir(tmp_path).exists()

    R.write_launch_record(tmp_path, 8765, False)

    assert R.launch_record_path(tmp_path).is_file()


def test_write_launch_record_leaves_no_temporary_file_behind(tmp_path):
    R.write_launch_record(tmp_path, 8765, False)

    entries = list(uaip_paths.uaip_dir(tmp_path).iterdir())
    assert entries == [R.launch_record_path(tmp_path)]


def test_write_launch_record_does_not_raise_when_the_directory_cannot_be_created(
    tmp_path, capsys
):
    # A file where the UAIP directory should be makes mkdir() fail with
    # FileExistsError/NotADirectoryError; write_launch_record() must report
    # this and return rather than propagate, since the record is a
    # convenience default a launch must not fail over.
    uaip_paths.uaip_dir(tmp_path).parent.mkdir(parents=True, exist_ok=True)
    uaip_paths.uaip_dir(tmp_path).write_bytes(b"not a directory")

    # Must not raise.
    R.write_launch_record(tmp_path, 8765, False)

    err = capsys.readouterr().err
    assert "WARNING" in err


# ---------------------------------------------------------------------------
# resolve_port() - explicit --port, else the record, else the well-known
# default; an explicit port never falls back to the record.
# ---------------------------------------------------------------------------


def test_resolve_port_uses_the_explicit_port_when_given(tmp_path):
    R.write_launch_record(tmp_path, 9001, False)

    assert R.resolve_port(12345, tmp_path) == 12345


def test_resolve_port_prefers_the_explicit_port_over_the_record(tmp_path):
    # The explicit port here is deliberately the same shape as a recorded
    # one, to make sure it is not being silently ignored in favour of the
    # (different) recorded value below.
    R.write_launch_record(tmp_path, 9001, False)

    assert R.resolve_port(4242, tmp_path) == 4242


def test_resolve_port_uses_the_record_when_no_explicit_port_is_given(tmp_path):
    R.write_launch_record(tmp_path, 9001, False)

    assert R.resolve_port(None, tmp_path) == 9001


def test_resolve_port_falls_back_to_the_default_without_a_record(tmp_path):
    assert R.resolve_port(None, tmp_path) == uaip_paths.DEFAULT_EDITOR_PORT


def test_resolve_port_falls_back_to_the_default_when_the_record_is_unusable(tmp_path):
    _write_record_file(tmp_path, b"{not json")

    assert R.resolve_port(None, tmp_path) == uaip_paths.DEFAULT_EDITOR_PORT
