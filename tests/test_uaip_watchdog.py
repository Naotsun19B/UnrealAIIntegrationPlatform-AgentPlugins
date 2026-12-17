# Copyright 2026 Naotsun. Licensed under the MIT License.

"""Unit tests for uaip_watchdog.py.

Covers the polling loop contract (MonitorResult / max_polls as the way to
exit an otherwise infinite loop from a test; the unresponsive counter's
increment, reset, and hold-steady rules; the LastStableAuthState cache that
makes the "answered, but not the way it should" branch reachable at all -
see expected_status_code()'s own docstring for why deriving the expectation
from the same ProbeResult it is compared against would make that branch
dead code), the lock contract (two-stage acquisition, the four
interpretation failures that must be left alone rather than treated as
stale, PID liveness on both the Windows handle path and the signal-0 path,
and _owns_lock()'s fail-towards-owned direction), and the token-leak-guard
invariants this module owns (the
RedactingFormatter masks a 32-hex fragment reaching the log through both a
plain message and an exception traceback; a non-loopback --host is rejected
with exit(2) before any lock I/O happens).

No sockets and no real editor: _monitor_loop() is driven directly with
uaip_probe.probe_tcp() / probe_endpoints() and uaip_crash's marker check
monkeypatched to a scripted sequence, and _sleep is the module's own
indirection point for skipping the real delay between polls. Lock and
logging tests use tmp_path so the whole suite stays within a seconds-not-
minutes budget with no network dependency.

The one exception is the liveness group, which does start real processes:
the defect it guards against only appears for a process the asking one is
not the parent of, so every stand-in for that - a mocked call, a process
started the ordinary way - reproduces the passing case rather than the
failing one. Those processes are short-lived and are stopped again when the
test ends.
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest

import uaip_crash
import uaip_paths
import uaip_probe as P
import uaip_validation as V
import uaip_watchdog as W

# ---------------------------------------------------------------------------
# Shared helpers.
# ---------------------------------------------------------------------------


def _result(
    status_code: int | None,
    auth_state: P.AuthState,
    mode: P.ProbeMode = P.ProbeMode.FULL_HTTP,
) -> P.ProbeResult:
    return P.ProbeResult(
        port_listening=None,
        ping_ok=status_code == 200,
        status_code=status_code,
        mode=mode,
        auth_state=auth_state,
        detail="probe detail",
    )


def _scripted(values):
    """Return a callable that yields the next value from `values` on each call."""
    iterator = iter(values)

    def _fake(*args, **kwargs):
        del args, kwargs
        return next(iterator)

    return _fake


def _write_lock_json(
    lock_path: Path,
    pid: int = 12345,
    nonce: str = "existing-nonce",
    project_root: str = "C:/Some/Project",
) -> None:
    lock_path.write_text(
        json.dumps({"pid": pid, "nonce": nonce, "project_root": project_root}),
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# expected_status_code() / initial_auth_state() - the table itself.
# ---------------------------------------------------------------------------


def test_expected_status_code_full_http_required_not_sent_is_401():
    assert (
        W.expected_status_code(P.ProbeMode.FULL_HTTP, P.AuthState.REQUIRED_NOT_SENT)
        == 401
    )


def test_expected_status_code_full_http_not_enforced_is_200():
    assert (
        W.expected_status_code(P.ProbeMode.FULL_HTTP, P.AuthState.NOT_ENFORCED) == 200
    )


@pytest.mark.parametrize("auth_state", list(P.AuthState))
def test_expected_status_code_mcp_only_is_always_200(auth_state):
    assert W.expected_status_code(P.ProbeMode.MCP_ONLY, auth_state) == 200


def test_initial_auth_state_full_http_is_required_not_sent():
    assert W.initial_auth_state(P.ProbeMode.FULL_HTTP) is P.AuthState.REQUIRED_NOT_SENT


def test_initial_auth_state_mcp_only_is_passed():
    assert W.initial_auth_state(P.ProbeMode.MCP_ONLY) is P.AuthState.PASSED


# ---------------------------------------------------------------------------
# _monitor_loop() - max_polls as the test-only exit, and the counter.
# ---------------------------------------------------------------------------


def _run_loop(monkeypatch, tmp_path, *, tcp_results, endpoint_results, **kwargs):
    """Drive _monitor_loop() with a scripted TCP/HTTP sequence and no real sleep."""
    monkeypatch.setattr(W, "_sleep", lambda seconds: None)
    monkeypatch.setattr(W.uaip_probe, "probe_tcp", _scripted(tcp_results))
    monkeypatch.setattr(W.uaip_probe, "probe_endpoints", _scripted(endpoint_results))
    monkeypatch.setattr(W.uaip_crash, "is_crash_marker_present", lambda uaip_dir: False)
    monkeypatch.setattr(W, "_owns_lock", lambda *a, **k: True)

    logger = logging.getLogger(f"test.uaip.watchdog.{id(kwargs)}")
    logger.setLevel(logging.INFO)

    defaults = dict(
        logger=logger,
        host="127.0.0.1",
        port=8765,
        project_root=tmp_path,
        uaip_directory=tmp_path / "Saved" / "UAIP",
        lock_path=tmp_path / "watchdog.lock",
        lock_nonce="test-nonce",
        mode_hint=P.ProbeMode.FULL_HTTP,
        poll_interval=5,
        freeze_threshold=5,
        idle_exit_threshold=W.DEFAULT_IDLE_EXIT_THRESHOLD,
    )
    defaults.update(kwargs)
    return W._monitor_loop(**defaults), logger


def test_monitor_loop_exits_on_max_polls_with_no_exit_reason(monkeypatch, tmp_path):
    result, _logger = _run_loop(
        monkeypatch,
        tmp_path,
        tcp_results=[True, True],
        endpoint_results=[
            _result(401, P.AuthState.REQUIRED_NOT_SENT),
            _result(401, P.AuthState.REQUIRED_NOT_SENT),
        ],
        max_polls=2,
    )
    assert result.exit_reason is None
    assert result.polls_performed == 2


def test_monitor_loop_counter_increments_then_resets_on_recovery(monkeypatch, tmp_path, caplog):
    caplog.set_level(logging.INFO)
    result, _logger = _run_loop(
        monkeypatch,
        tmp_path,
        tcp_results=[True, True, True],
        endpoint_results=[
            _result(401, P.AuthState.REQUIRED_NOT_SENT),  # healthy
            _result(None, P.AuthState.UNKNOWN),            # unresponsive
            _result(401, P.AuthState.REQUIRED_NOT_SENT),   # healthy again
        ],
        max_polls=3,
    )
    assert result.exit_reason is None
    assert result.consecutive_unresponsive_polls == 0


def test_monitor_loop_warns_once_at_the_freeze_threshold_but_keeps_monitoring(
    monkeypatch, tmp_path, caplog
):
    caplog.set_level(logging.INFO)
    result, logger = _run_loop(
        monkeypatch,
        tmp_path,
        tcp_results=[True, True],
        endpoint_results=[
            _result(None, P.AuthState.UNKNOWN),
            _result(None, P.AuthState.UNKNOWN),
        ],
        max_polls=2,
        freeze_threshold=2,
    )
    # Reaching the threshold is not a reason to stop.
    assert result.exit_reason is None
    assert result.consecutive_unresponsive_polls == 2

    warnings = [
        record
        for record in caplog.records
        if record.name == logger.name and record.levelno == logging.WARNING
    ]
    assert len(warnings) == 1
    assert "has not answered" in warnings[0].getMessage()


def test_monitor_loop_unexpected_status_warns_and_leaves_the_counter_untouched(
    monkeypatch, tmp_path, caplog
):
    caplog.set_level(logging.INFO)
    result, logger = _run_loop(
        monkeypatch,
        tmp_path,
        tcp_results=[True, True, True],
        endpoint_results=[
            _result(None, P.AuthState.UNKNOWN),          # unresponsive -> counter 1
            # Unexpected status with an UNKNOWN auth_state never updates the
            # stable cache, so this mismatch persists rather than resolving.
            _result(500, P.AuthState.UNKNOWN),            # unexpected -> counter held at 1
            _result(None, P.AuthState.UNKNOWN),           # unresponsive -> counter 2
        ],
        max_polls=3,
        freeze_threshold=5,
    )
    assert result.consecutive_unresponsive_polls == 2

    warnings = [
        record
        for record in caplog.records
        if record.name == logger.name and record.levelno == logging.WARNING
    ]
    assert len(warnings) == 1
    assert "Expected HTTP 401 but the editor answered 500" in warnings[0].getMessage()


def test_monitor_loop_immediate_auth_update_limits_the_warning_to_one(
    monkeypatch, tmp_path, caplog
):
    # An editor that restarted with authentication disabled answers 200
    # forever afterwards. Without the immediate cache update this would warn
    # every poll; with it, the mismatch is reported exactly once, on the poll
    # that noticed the change.
    caplog.set_level(logging.INFO)
    result, logger = _run_loop(
        monkeypatch,
        tmp_path,
        tcp_results=[True, True, True, True],
        endpoint_results=[
            _result(401, P.AuthState.REQUIRED_NOT_SENT),  # healthy, expected 401
            _result(200, P.AuthState.NOT_ENFORCED),        # mismatch (expected still 401) -> WARNING
            _result(200, P.AuthState.NOT_ENFORCED),        # now expected is 200 -> healthy
            _result(200, P.AuthState.NOT_ENFORCED),        # still healthy, no repeat INFO
        ],
        max_polls=4,
    )
    assert result.consecutive_unresponsive_polls == 0

    warnings = [
        record
        for record in caplog.records
        if record.name == logger.name and record.levelno == logging.WARNING
    ]
    assert len(warnings) == 1


def test_monitor_loop_port_closed_holds_the_counter_and_never_checks_the_lock(
    monkeypatch, tmp_path, caplog
):
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(W, "_sleep", lambda seconds: None)
    monkeypatch.setattr(W.uaip_probe, "probe_tcp", _scripted([False, False]))
    monkeypatch.setattr(W.uaip_crash, "is_crash_marker_present", lambda uaip_dir: False)

    def _forbidden(*args, **kwargs):
        raise AssertionError("must not be reached on the port-closed path")

    monkeypatch.setattr(W.uaip_probe, "probe_endpoints", _forbidden)
    monkeypatch.setattr(W, "_owns_lock", _forbidden)

    logger = logging.getLogger("test.uaip.watchdog.port_closed")
    logger.setLevel(logging.INFO)

    result = W._monitor_loop(
        logger=logger,
        host="127.0.0.1",
        port=8765,
        project_root=tmp_path,
        uaip_directory=tmp_path / "Saved" / "UAIP",
        lock_path=tmp_path / "watchdog.lock",
        lock_nonce="test-nonce",
        mode_hint=P.ProbeMode.FULL_HTTP,
        poll_interval=5,
        freeze_threshold=5,
        idle_exit_threshold=5,
        max_polls=2,
    )

    assert result.exit_reason is None
    assert result.consecutive_unresponsive_polls == 0
    assert result.polls_performed == 2
    # Held below idle_exit_threshold (5), so the run is not concluded yet -
    # the closed-port streak is still tracked, just not acted on.
    assert result.consecutive_absent_polls == 2


# ---------------------------------------------------------------------------
# _monitor_loop() - the idle-exit counter: a separate streak from the
# unresponsive one above, tracking "nothing is listening and no crash
# marker". Reaching idle_exit_threshold ends the run (unlike the unresponsive
# streak, which never does); a healthy or unresponsive poll in between resets
# it because a live listener is not what an editor gone for good leaves
# behind; and a crash marker or a lock takeover on the way there is still
# reported through its own MonitorExit, never masked by this one.
# ---------------------------------------------------------------------------


def test_monitor_loop_exits_when_the_editor_closed_normally(monkeypatch, tmp_path):
    monkeypatch.setattr(W, "_sleep", lambda seconds: None)
    monkeypatch.setattr(W.uaip_probe, "probe_tcp", _scripted([False, False, False]))
    monkeypatch.setattr(W.uaip_crash, "is_crash_marker_present", lambda uaip_dir: False)

    def _forbidden(*args, **kwargs):
        raise AssertionError("must not be reached once the port is closed")

    monkeypatch.setattr(W.uaip_probe, "probe_endpoints", _forbidden)
    monkeypatch.setattr(W, "_owns_lock", _forbidden)

    logger = logging.getLogger("test.uaip.watchdog.editor_closed")
    logger.setLevel(logging.INFO)

    result = W._monitor_loop(
        logger=logger,
        host="127.0.0.1",
        port=8765,
        project_root=tmp_path,
        uaip_directory=tmp_path / "Saved" / "UAIP",
        lock_path=tmp_path / "watchdog.lock",
        lock_nonce="test-nonce",
        mode_hint=P.ProbeMode.FULL_HTTP,
        poll_interval=5,
        freeze_threshold=5,
        idle_exit_threshold=3,
    )

    assert result.exit_reason is W.MonitorExit.EDITOR_CLOSED
    assert result.polls_performed == 3
    assert result.consecutive_absent_polls == 3


def test_monitor_loop_idle_exit_counter_resets_on_a_healthy_response(
    monkeypatch, tmp_path
):
    # Two closed-port polls, then the listener comes back (a restart in
    # progress, from this loop's point of view), then two more closed-port
    # polls: the reset means the streak that matters at the end is the second
    # one, not the sum of both.
    result, _logger = _run_loop(
        monkeypatch,
        tmp_path,
        tcp_results=[False, False, True, False, False],
        endpoint_results=[_result(401, P.AuthState.REQUIRED_NOT_SENT)],
        idle_exit_threshold=3,
        max_polls=5,
    )

    assert result.exit_reason is None
    assert result.consecutive_absent_polls == 2


def test_monitor_loop_idle_exit_counter_resets_then_reaches_the_threshold(
    monkeypatch, tmp_path
):
    result, _logger = _run_loop(
        monkeypatch,
        tmp_path,
        tcp_results=[False, False, True, False, False, False],
        endpoint_results=[_result(401, P.AuthState.REQUIRED_NOT_SENT)],
        idle_exit_threshold=3,
    )

    assert result.exit_reason is W.MonitorExit.EDITOR_CLOSED
    assert result.polls_performed == 6
    assert result.consecutive_absent_polls == 3


def test_monitor_loop_crash_detection_takes_priority_over_the_idle_exit_threshold(
    monkeypatch, tmp_path
):
    # idle_exit_threshold=1 would end the run as EDITOR_CLOSED on the very
    # first closed-port poll if the crash marker were not checked first.
    monkeypatch.setattr(W, "_sleep", lambda seconds: None)
    monkeypatch.setattr(W.uaip_probe, "probe_tcp", _scripted([False]))
    monkeypatch.setattr(W.uaip_crash, "is_crash_marker_present", lambda uaip_dir: True)

    logger = logging.getLogger("test.uaip.watchdog.idle_exit_vs_crash")
    logger.setLevel(logging.INFO)

    result = W._monitor_loop(
        logger=logger,
        host="127.0.0.1",
        port=8765,
        project_root=tmp_path,
        uaip_directory=tmp_path / "Saved" / "UAIP",
        lock_path=tmp_path / "watchdog.lock",
        lock_nonce="test-nonce",
        mode_hint=P.ProbeMode.FULL_HTTP,
        poll_interval=5,
        freeze_threshold=5,
        idle_exit_threshold=1,
    )

    assert result.exit_reason is W.MonitorExit.CRASH_DETECTED
    assert result.polls_performed == 1


def test_monitor_loop_lock_takeover_takes_priority_over_the_idle_exit_threshold(
    monkeypatch, tmp_path
):
    # Two closed-port polls (below idle_exit_threshold=3), then the listener
    # comes back but the lock has been taken over in the meantime: LOCK_LOST
    # must win even though a closed-port poll never gets a chance to reach 3.
    monkeypatch.setattr(W, "_sleep", lambda seconds: None)
    monkeypatch.setattr(W.uaip_probe, "probe_tcp", _scripted([False, False, True]))
    monkeypatch.setattr(W.uaip_crash, "is_crash_marker_present", lambda uaip_dir: False)
    monkeypatch.setattr(
        W.uaip_probe,
        "probe_endpoints",
        _scripted([_result(401, P.AuthState.REQUIRED_NOT_SENT)]),
    )
    monkeypatch.setattr(W, "_owns_lock", lambda *a, **k: False)

    logger = logging.getLogger("test.uaip.watchdog.idle_exit_vs_lock")
    logger.setLevel(logging.INFO)

    result = W._monitor_loop(
        logger=logger,
        host="127.0.0.1",
        port=8765,
        project_root=tmp_path,
        uaip_directory=tmp_path / "Saved" / "UAIP",
        lock_path=tmp_path / "watchdog.lock",
        lock_nonce="test-nonce",
        mode_hint=P.ProbeMode.FULL_HTTP,
        poll_interval=5,
        freeze_threshold=5,
        idle_exit_threshold=3,
    )

    assert result.exit_reason is W.MonitorExit.LOCK_LOST
    assert result.polls_performed == 3
    assert result.consecutive_absent_polls == 0


def test_monitor_loop_detects_a_crash(monkeypatch, tmp_path):
    monkeypatch.setattr(W, "_sleep", lambda seconds: None)
    monkeypatch.setattr(W.uaip_probe, "probe_tcp", _scripted([False]))
    monkeypatch.setattr(W.uaip_crash, "is_crash_marker_present", lambda uaip_dir: True)

    logger = logging.getLogger("test.uaip.watchdog.crash")
    logger.setLevel(logging.INFO)

    result = W._monitor_loop(
        logger=logger,
        host="127.0.0.1",
        port=8765,
        project_root=tmp_path,
        uaip_directory=tmp_path / "Saved" / "UAIP",
        lock_path=tmp_path / "watchdog.lock",
        lock_nonce="test-nonce",
        mode_hint=P.ProbeMode.FULL_HTTP,
        poll_interval=5,
        freeze_threshold=5,
        idle_exit_threshold=5,
    )

    assert result.exit_reason is W.MonitorExit.CRASH_DETECTED
    assert result.polls_performed == 1


def test_monitor_loop_stands_down_when_the_lock_is_lost(monkeypatch, tmp_path):
    monkeypatch.setattr(W, "_sleep", lambda seconds: None)
    monkeypatch.setattr(W.uaip_probe, "probe_tcp", _scripted([True]))
    monkeypatch.setattr(
        W.uaip_probe,
        "probe_endpoints",
        _scripted([_result(401, P.AuthState.REQUIRED_NOT_SENT)]),
    )
    monkeypatch.setattr(W, "_owns_lock", lambda *a, **k: False)

    logger = logging.getLogger("test.uaip.watchdog.lock_lost")
    logger.setLevel(logging.INFO)

    result = W._monitor_loop(
        logger=logger,
        host="127.0.0.1",
        port=8765,
        project_root=tmp_path,
        uaip_directory=tmp_path / "Saved" / "UAIP",
        lock_path=tmp_path / "watchdog.lock",
        lock_nonce="test-nonce",
        mode_hint=P.ProbeMode.FULL_HTTP,
        poll_interval=5,
        freeze_threshold=5,
        idle_exit_threshold=5,
    )

    assert result.exit_reason is W.MonitorExit.LOCK_LOST
    assert result.polls_performed == 1


def test_monitor_loop_probes_immediately_and_sleeps_only_at_the_end_of_each_iteration(
    monkeypatch, tmp_path
):
    # The sleep sits at the end of the loop body specifically so that a crash
    # already sitting there when the loop starts is noticed on the first poll
    # rather than after a full interval's wait - see _monitor_loop()'s own
    # docstring. This test pins that ordering down instead of relying on
    # reading the source: every poll's probes must run before that poll's
    # sleep, and the very first thing the loop does must be a probe.
    call_order: list[str] = []

    def _fake_sleep(seconds):
        del seconds
        call_order.append("sleep")

    def _fake_probe_tcp(host, port, *args, **kwargs):
        del host, port, args, kwargs
        call_order.append("probe_tcp")
        return True

    def _fake_probe_endpoints(host, port, mode_hint=None):
        del host, port, mode_hint
        call_order.append("probe_endpoints")
        return _result(401, P.AuthState.REQUIRED_NOT_SENT)

    monkeypatch.setattr(W, "_sleep", _fake_sleep)
    monkeypatch.setattr(W.uaip_probe, "probe_tcp", _fake_probe_tcp)
    monkeypatch.setattr(W.uaip_probe, "probe_endpoints", _fake_probe_endpoints)
    monkeypatch.setattr(W.uaip_crash, "is_crash_marker_present", lambda uaip_dir: False)
    monkeypatch.setattr(W, "_owns_lock", lambda *a, **k: True)

    logger = logging.getLogger("test.uaip.watchdog.sleep_order")
    logger.setLevel(logging.INFO)

    # max_polls=3: the loop returns before sleeping on the poll that reaches
    # the budget, so two full iterations (each ending in a sleep) are expected
    # ahead of a third, sleep-less one.
    W._monitor_loop(
        logger=logger,
        host="127.0.0.1",
        port=8765,
        project_root=tmp_path,
        uaip_directory=tmp_path / "Saved" / "UAIP",
        lock_path=tmp_path / "watchdog.lock",
        lock_nonce="test-nonce",
        mode_hint=P.ProbeMode.FULL_HTTP,
        poll_interval=5,
        freeze_threshold=5,
        idle_exit_threshold=5,
        max_polls=3,
    )

    assert call_order[0] == "probe_tcp"

    sleep_indices = [i for i, entry in enumerate(call_order) if entry == "sleep"]
    assert len(sleep_indices) == 2
    for index in sleep_indices:
        # Immediately preceded by this same iteration's two probes, never by
        # a sleep left over from the previous one.
        assert call_order[index - 1] == "probe_endpoints"
        assert call_order[index - 2] == "probe_tcp"


# ---------------------------------------------------------------------------
# acquire_lock() - two-stage acquisition.
# ---------------------------------------------------------------------------


def test_acquire_lock_creates_a_new_record(tmp_path):
    lock_path = tmp_path / "watchdog.lock"

    acquisition = W.acquire_lock(lock_path, tmp_path)

    assert acquisition.outcome is W.LockOutcome.ACQUIRED
    assert acquisition.nonce is not None
    record = W._read_lock_record(lock_path)
    assert record is not None
    assert record.pid == os.getpid()
    assert record.nonce == acquisition.nonce
    assert record.project_root == str(tmp_path)


def test_acquire_lock_declines_when_another_instance_is_alive_for_the_same_project(
    tmp_path, monkeypatch
):
    lock_path = tmp_path / "watchdog.lock"
    _write_lock_json(lock_path, pid=99999, project_root=str(tmp_path))
    monkeypatch.setattr(W, "is_pid_running", lambda pid: True)

    acquisition = W.acquire_lock(lock_path, tmp_path)

    assert acquisition.outcome is W.LockOutcome.HELD_BY_OTHER
    assert acquisition.nonce is None
    # The competing record must be left untouched.
    assert W._read_lock_record(lock_path).pid == 99999


def test_acquire_lock_steals_when_the_recorded_pid_is_dead(tmp_path, monkeypatch):
    lock_path = tmp_path / "watchdog.lock"
    _write_lock_json(lock_path, pid=99999, project_root=str(tmp_path))
    monkeypatch.setattr(W, "is_pid_running", lambda pid: False)

    acquisition = W.acquire_lock(lock_path, tmp_path)

    assert acquisition.outcome is W.LockOutcome.ACQUIRED
    record = W._read_lock_record(lock_path)
    assert record.pid == os.getpid()
    assert record.nonce == acquisition.nonce


def test_acquire_lock_steals_when_alive_but_for_a_different_project(tmp_path, monkeypatch):
    other_project = tmp_path / "other"
    other_project.mkdir()
    lock_path = tmp_path / "watchdog.lock"
    _write_lock_json(lock_path, pid=99999, project_root=str(other_project))
    monkeypatch.setattr(W, "is_pid_running", lambda pid: True)

    acquisition = W.acquire_lock(lock_path, tmp_path)

    assert acquisition.outcome is W.LockOutcome.ACQUIRED
    record = W._read_lock_record(lock_path)
    assert record.project_root == str(tmp_path)


def test_acquire_lock_gives_up_on_an_old_format_plain_pid_lock(tmp_path):
    # The previous implementation wrote str(os.getpid()) - a bare number,
    # which parses as a JSON int rather than an object. The first start
    # after an upgrade is guaranteed to meet this once.
    lock_path = tmp_path / "watchdog.lock"
    lock_path.write_text("12345", encoding="utf-8")

    acquisition = W.acquire_lock(lock_path, tmp_path)

    assert acquisition.outcome is W.LockOutcome.UNINTERPRETABLE
    assert acquisition.nonce is None
    # An uninterpretable lock is left alone, not silently replaced.
    assert lock_path.read_text(encoding="utf-8") == "12345"


def test_acquire_lock_gives_up_on_malformed_json(tmp_path):
    lock_path = tmp_path / "watchdog.lock"
    lock_path.write_text("{not-valid-json", encoding="utf-8")

    acquisition = W.acquire_lock(lock_path, tmp_path)

    assert acquisition.outcome is W.LockOutcome.UNINTERPRETABLE
    assert lock_path.read_text(encoding="utf-8") == "{not-valid-json"


def test_acquire_lock_gives_up_on_an_oversized_record(tmp_path):
    lock_path = tmp_path / "watchdog.lock"
    lock_path.write_text("x" * (W.MAX_LOCK_RECORD_BYTES + 1), encoding="utf-8")

    acquisition = W.acquire_lock(lock_path, tmp_path)

    assert acquisition.outcome is W.LockOutcome.UNINTERPRETABLE


@pytest.mark.parametrize("bad_pid", [True, False, 0, -1, "12345"])
def test_acquire_lock_gives_up_on_an_unusable_pid_field(tmp_path, bad_pid):
    lock_path = tmp_path / "watchdog.lock"
    lock_path.write_text(
        json.dumps({"pid": bad_pid, "nonce": "n", "project_root": str(tmp_path)}),
        encoding="utf-8",
    )

    acquisition = W.acquire_lock(lock_path, tmp_path)

    assert acquisition.outcome is W.LockOutcome.UNINTERPRETABLE


# ---------------------------------------------------------------------------
# release_lock() / _owns_lock().
# ---------------------------------------------------------------------------


def test_release_lock_removes_the_record_when_the_nonce_matches(tmp_path):
    lock_path = tmp_path / "watchdog.lock"
    acquisition = W.acquire_lock(lock_path, tmp_path)

    W.release_lock(lock_path, acquisition.nonce)

    assert not lock_path.exists()


def test_release_lock_is_a_no_op_for_a_none_nonce(tmp_path):
    lock_path = tmp_path / "watchdog.lock"
    _write_lock_json(lock_path)

    W.release_lock(lock_path, None)

    assert lock_path.exists()


def test_release_lock_leaves_a_takeover_records_lock_alone(tmp_path):
    lock_path = tmp_path / "watchdog.lock"
    acquisition = W.acquire_lock(lock_path, tmp_path)
    # Simulate another instance taking over the lock in the meantime.
    _write_lock_json(
        lock_path, pid=os.getpid(), nonce="someone-elses-nonce", project_root=str(tmp_path)
    )

    W.release_lock(lock_path, acquisition.nonce)

    assert lock_path.exists()
    assert W._read_lock_record(lock_path).nonce == "someone-elses-nonce"


def test_owns_lock_true_when_the_nonce_matches(tmp_path):
    lock_path = tmp_path / "watchdog.lock"
    acquisition = W.acquire_lock(lock_path, tmp_path)

    assert W._owns_lock(lock_path, acquisition.nonce) is True


def test_owns_lock_false_when_the_nonce_differs(tmp_path):
    lock_path = tmp_path / "watchdog.lock"
    W.acquire_lock(lock_path, tmp_path)

    assert W._owns_lock(lock_path, "not-the-real-nonce") is False


def test_owns_lock_fails_open_when_the_record_cannot_be_read(tmp_path):
    # No lock file at all: a record that cannot be read right now says
    # nothing about ownership, so this must answer "still owned".
    lock_path = tmp_path / "watchdog.lock"

    assert W._owns_lock(lock_path, "any-nonce") is True


# ---------------------------------------------------------------------------
# is_pid_running() - against real processes, and per branch of each platform
# path.
# ---------------------------------------------------------------------------

# Long enough that the assertion below runs while the process is unambiguously
# still there, short enough that one left behind by a hard test interruption is
# gone before anybody notices it.
_ORPHAN_LIFETIME_SECONDS = 8

# Windows creation flag for a process with no console and no tie to the caller's
# console session - the shape the launcher starts the watchdog in. Named here
# rather than taken from subprocess so the value stays readable on the platforms
# where that attribute does not exist.
_DETACHED_PROCESS = 0x00000008

# Enough to stop a process, and nothing else. Used only to clean up after the
# orphan test.
_PROCESS_TERMINATE = 0x0001


def _spawn_orphan() -> int:
    """Start a live process this one is not the parent of, and return its id.

    The intermediate process exists only to be the parent and then exit
    immediately. That detour is the whole point: asking about one's own child
    is the single case the previous implementation answered correctly, so a
    plain subprocess.Popen would have passed against the defect this guards.
    """
    spawner_source = (
        "import subprocess, sys; "
        "print(subprocess.Popen("
        "[sys.executable, '-c', "
        f"'import time; time.sleep({_ORPHAN_LIFETIME_SECONDS})'], "
        f"creationflags={_DETACHED_PROCESS}).pid)"
    )

    completed = subprocess.run(
        [sys.executable, "-c", spawner_source],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return int(completed.stdout.strip())


def _terminate_orphan(pid: int) -> None:
    """Stop a process this one did not spawn, ignoring every way that can fail.

    Popen.terminate() is not available here - there is no Popen object for a
    process whose parent has exited - so the handle is opened directly. c_void_p
    rather than the default integer return type because a handle value can be
    wider than a C int, and a truncated one would name something else.
    """
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.TerminateProcess.argtypes = (ctypes.c_void_p, ctypes.c_uint)
    kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)

    handle = kernel32.OpenProcess(_PROCESS_TERMINATE, False, pid)
    if not handle:
        return

    try:
        kernel32.TerminateProcess(handle, 1)
    finally:
        kernel32.CloseHandle(handle)


@pytest.mark.skipif(os.name != "nt", reason="detached spawning is Windows-specific")
def test_is_pid_running_is_true_for_a_live_process_started_by_someone_else():
    # The regression this file exists for: a watchdog reading a lock record
    # always asks about a process whose parent has already exited, and reporting
    # that one as dead is what let a live holder's lock be taken away.
    pid = _spawn_orphan()
    try:
        assert W.is_pid_running(pid) is True
    finally:
        _terminate_orphan(pid)


def test_is_pid_running_is_true_for_this_very_process():
    assert W.is_pid_running(os.getpid()) is True


def test_is_pid_running_is_false_for_a_process_that_has_already_exited():
    # Held through a Popen object so the id cannot be handed to a new process
    # between the exit and the question.
    process = subprocess.Popen([sys.executable, "-c", "pass"])
    process.wait(timeout=30)

    assert W.is_pid_running(process.pid) is False


# ---------------------------------------------------------------------------
# is_pid_running() - the Windows handle path, one test per row of the table in
# its docstring. The three calls into the OS are stubbed so that each row can
# be reached without a real process in the matching state; the rows themselves
# are covered against real processes above.
# ---------------------------------------------------------------------------


def test_windows_liveness_is_dead_when_no_process_carries_the_id(monkeypatch):
    monkeypatch.setattr(W, "_windows_open_process", lambda pid: (None, 87))

    assert W._is_pid_running_windows(12345) is False


def test_windows_liveness_is_alive_when_the_handle_is_refused(monkeypatch):
    # ERROR_ACCESS_DENIED: it is there, this process may just not look at it.
    monkeypatch.setattr(W, "_windows_open_process", lambda pid: (None, 5))

    assert W._is_pid_running_windows(12345) is True


def test_windows_liveness_is_alive_for_an_unexplained_open_failure(monkeypatch):
    monkeypatch.setattr(W, "_windows_open_process", lambda pid: (None, 1234))

    assert W._is_pid_running_windows(12345) is True


def test_windows_liveness_is_alive_while_the_exit_code_says_still_running(monkeypatch):
    closed = []
    monkeypatch.setattr(W, "_windows_open_process", lambda pid: (4321, 0))
    monkeypatch.setattr(W, "_windows_process_exit_code", lambda handle: 259)
    monkeypatch.setattr(W, "_windows_close_handle", closed.append)

    assert W._is_pid_running_windows(12345) is True
    assert closed == [4321]


def test_windows_liveness_is_dead_once_the_exit_code_has_settled(monkeypatch):
    closed = []
    monkeypatch.setattr(W, "_windows_open_process", lambda pid: (4321, 0))
    monkeypatch.setattr(W, "_windows_process_exit_code", lambda handle: 0)
    monkeypatch.setattr(W, "_windows_close_handle", closed.append)

    assert W._is_pid_running_windows(12345) is False
    assert closed == [4321]


def test_windows_liveness_is_alive_when_the_exit_code_cannot_be_read(monkeypatch):
    # The handle opened, so the process exists; only the second query failed,
    # and that says nothing about whether it has ended.
    monkeypatch.setattr(W, "_windows_open_process", lambda pid: (4321, 0))
    monkeypatch.setattr(W, "_windows_process_exit_code", lambda handle: None)
    monkeypatch.setattr(W, "_windows_close_handle", lambda handle: None)

    assert W._is_pid_running_windows(12345) is True


def test_windows_liveness_closes_the_handle_even_when_the_query_raises(monkeypatch):
    closed = []

    def _raise(handle):
        del handle
        raise OSError("the query itself failed")

    monkeypatch.setattr(W, "_windows_open_process", lambda pid: (4321, 0))
    monkeypatch.setattr(W, "_windows_process_exit_code", _raise)
    monkeypatch.setattr(W, "_windows_close_handle", closed.append)

    with pytest.raises(OSError):
        W._is_pid_running_windows(12345)

    assert closed == [4321]


# ---------------------------------------------------------------------------
# is_pid_running() - the signal-0 path used everywhere except Windows.
# ---------------------------------------------------------------------------


def test_posix_liveness_process_lookup_error_is_dead(monkeypatch):
    def _raise(pid, sig):
        del pid, sig
        raise ProcessLookupError()

    monkeypatch.setattr(W.os, "kill", _raise)
    assert W._is_pid_running_posix(12345) is False


def test_posix_liveness_permission_error_is_alive(monkeypatch):
    def _raise(pid, sig):
        del pid, sig
        raise PermissionError()

    monkeypatch.setattr(W.os, "kill", _raise)
    assert W._is_pid_running_posix(12345) is True


def test_posix_liveness_other_oserror_is_alive_fail_safe(monkeypatch):
    def _raise(pid, sig):
        del pid, sig
        raise OSError(13, "some other failure")

    monkeypatch.setattr(W.os, "kill", _raise)
    assert W._is_pid_running_posix(12345) is True


def test_posix_liveness_no_exception_is_alive(monkeypatch):
    monkeypatch.setattr(W.os, "kill", lambda pid, sig: None)
    assert W._is_pid_running_posix(12345) is True


def test_is_pid_running_takes_the_handle_path_on_windows(monkeypatch):
    monkeypatch.setattr(W.os, "name", "nt")
    monkeypatch.setattr(W, "_is_pid_running_windows", lambda pid: True)
    monkeypatch.setattr(W, "_is_pid_running_posix", lambda pid: False)

    assert W.is_pid_running(12345) is True


def test_is_pid_running_takes_the_signal_path_elsewhere(monkeypatch):
    monkeypatch.setattr(W.os, "name", "posix")
    monkeypatch.setattr(W, "_is_pid_running_windows", lambda pid: False)
    monkeypatch.setattr(W, "_is_pid_running_posix", lambda pid: True)

    assert W.is_pid_running(12345) is True


# ---------------------------------------------------------------------------
# The RedactingFormatter masks a 32-hex fragment, whether it arrives through
# a plain message or through an exception traceback.
# ---------------------------------------------------------------------------


def test_configure_logging_redacts_hex_passed_directly_to_info(tmp_path):
    uaip_dir = tmp_path / "Saved" / "UAIP"
    logger = W.configure_logging(uaip_dir)
    try:
        secret_hex = "0123456789abcdef0123456789abcdef"
        logger.info("Authorization: Bearer %s", secret_hex)
        for handler in logger.handlers:
            handler.flush()

        content = (uaip_dir / uaip_paths.WATCHDOG_LOG_FILENAME).read_text(encoding="utf-8")
        assert secret_hex not in content
        assert V.REDACTION_PLACEHOLDER in content
    finally:
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()


def test_configure_logging_redacts_hex_in_an_exception_traceback(tmp_path):
    uaip_dir = tmp_path / "Saved" / "UAIP"
    logger = W.configure_logging(uaip_dir)
    try:
        secret_hex = "fedcba9876543210fedcba9876543210"
        try:
            raise RuntimeError(f"token {secret_hex} rejected")
        except RuntimeError:
            logger.exception("Watchdog stopped by an unexpected error.")
        for handler in logger.handlers:
            handler.flush()

        content = (uaip_dir / uaip_paths.WATCHDOG_LOG_FILENAME).read_text(encoding="utf-8")
        assert secret_hex not in content
        assert V.REDACTION_PLACEHOLDER in content
    finally:
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()


# ---------------------------------------------------------------------------
# Log rotation: sizing and resilience to a refused rename.
# ---------------------------------------------------------------------------


def test_configure_logging_sizes_the_rotation_at_five_mib_times_three(tmp_path):
    # WatchDog.log is written every poll interval rather than only on events,
    # so it needs more headroom than a log that only records the rare thing -
    # this pins the constant down against being confused with the launcher's
    # once-per-launch spawn-log threshold again.
    uaip_dir = tmp_path / "Saved" / "UAIP"
    logger = W.configure_logging(uaip_dir)
    try:
        handler = logger.handlers[0]
        assert isinstance(handler, W.ResilientRotatingFileHandler)
        assert handler.maxBytes == 5 * 1024 * 1024
        assert handler.backupCount == 3
    finally:
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()


def test_resilient_handler_absorbs_a_refused_rollover_and_keeps_appending(
    tmp_path, monkeypatch
):
    log_path = tmp_path / "resilient.log"
    handler = W.ResilientRotatingFileHandler(
        log_path,
        maxBytes=W.WATCHDOG_LOG_MAX_BYTES,
        backupCount=W.LOG_BACKUP_COUNT,
        encoding="utf-8",
    )
    handler.setFormatter(W.RedactingFormatter(W.LOG_FORMAT))

    def _refuse_rollover(self):
        del self
        raise PermissionError("another process still holds this file open")

    monkeypatch.setattr(
        logging.handlers.RotatingFileHandler, "doRollover", _refuse_rollover
    )

    try:
        # Two rollover attempts, as a size-triggered rollover would make one
        # per record once the file is oversized - the warning must not repeat.
        handler.doRollover()
        handler.emit(
            logging.LogRecord(
                name="test", level=logging.INFO, pathname=__file__, lineno=1,
                msg="first line", args=(), exc_info=None,
            )
        )
        handler.doRollover()
        handler.emit(
            logging.LogRecord(
                name="test", level=logging.INFO, pathname=__file__, lineno=2,
                msg="second line", args=(), exc_info=None,
            )
        )
        handler.flush()
    finally:
        handler.close()

    content = log_path.read_text(encoding="utf-8")
    assert "first line" in content
    assert "second line" in content
    assert content.count("Log rollover was refused") == 1


# ---------------------------------------------------------------------------
# A non-loopback --host is rejected with exit(2), before any lock file is
# touched.
# ---------------------------------------------------------------------------


def test_main_rejects_a_non_loopback_host_before_any_lock_io(tmp_path):
    with pytest.raises(SystemExit) as exc_info:
        W.main(
            [
                "--host", "evil.example.com",
                "--project-root", str(tmp_path),
                "--mode", "http",
            ]
        )

    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS
    lock_path = uaip_paths.uaip_dir(tmp_path) / uaip_paths.WATCHDOG_LOCK_FILENAME
    assert not lock_path.exists()


# ---------------------------------------------------------------------------
# _parse_args() - the CLI contract. Exercised directly rather than only
# through main(), since main() short-circuits on the lock before most
# argument-shape mistakes would otherwise be observed.
# ---------------------------------------------------------------------------


def test_parse_args_requires_mode(tmp_path):
    with pytest.raises(SystemExit) as exc_info:
        W._parse_args(["--project-root", str(tmp_path)])
    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS


def test_parse_args_rejects_auto_as_a_mode(tmp_path):
    # 'auto' is a valid uaip_probe mode hint but is deliberately excluded from
    # MODE_CHOICES - the expected status code is derived from the mode, so a
    # mode detected per poll would compare a value against itself.
    with pytest.raises(SystemExit) as exc_info:
        W._parse_args(["--project-root", str(tmp_path), "--mode", "auto"])
    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS


@pytest.mark.parametrize("mode", ["http", "mcp"])
def test_parse_args_accepts_http_and_mcp(tmp_path, mode):
    args = W._parse_args(["--project-root", str(tmp_path), "--mode", mode])
    assert args.mode == mode


def test_parse_args_rejects_a_token_file_argument(tmp_path):
    # This tool never reads a token file (see the module docstring); an
    # accepted --token-file argument would be a step toward it doing so.
    with pytest.raises(SystemExit) as exc_info:
        W._parse_args(
            [
                "--project-root", str(tmp_path),
                "--mode", "http",
                "--token-file", "some-file.txt",
            ]
        )
    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS


def test_parse_args_rejects_a_pid_argument(tmp_path):
    # The singleton lock is the only liveness mechanism this tool has; a
    # --pid argument would suggest a second, competing one.
    with pytest.raises(SystemExit) as exc_info:
        W._parse_args(
            ["--project-root", str(tmp_path), "--mode", "http", "--pid", "1234"]
        )
    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS


def test_parse_args_requires_project_root():
    with pytest.raises(SystemExit) as exc_info:
        W._parse_args(["--mode", "http"])
    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS


def test_parse_args_defaults(tmp_path):
    args = W._parse_args(["--project-root", str(tmp_path), "--mode", "http"])
    # Not "localhost": resolving it tries the IPv6 loopback (::1) first,
    # which a real editor never answers on, costing a refused-connection
    # retry on every poll.
    assert args.host == "127.0.0.1"
    assert args.port == uaip_paths.DEFAULT_EDITOR_PORT
    assert args.poll_interval_seconds == 5
    assert args.freeze_threshold == 5
    assert args.idle_exit_threshold == W.DEFAULT_IDLE_EXIT_THRESHOLD


def test_parse_args_rejects_idle_exit_threshold_below_one(tmp_path):
    args = W._parse_args(
        [
            "--project-root", str(tmp_path),
            "--mode", "http",
            "--idle-exit-threshold", "0",
        ]
    )
    with pytest.raises(SystemExit) as exc_info:
        W._validate_args(args)
    assert exc_info.value.code == V.EXIT_INVALID_ARGUMENTS
