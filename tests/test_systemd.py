"""Unit tests for `systemctl` output parsing and error handling."""

import subprocess
from datetime import UTC, datetime
from typing import Any

import pytest

from systemd_user_cron.systemd import (
    SystemdError,
    parse_show_output,
    parse_timestamp_usec,
    parse_list_timers_json,
    SubprocessSystemdClient,
)


def test_parse_timestamp_usec() -> None:
    """Positive epoch microseconds parse to UTC datetimes; invalid/unset/overflow values return None."""
    ts = parse_timestamp_usec(1_700_000_000_000_000)
    assert ts == datetime(2023, 11, 14, 22, 13, 20, tzinfo=UTC)
    assert parse_timestamp_usec(None) is None
    assert parse_timestamp_usec(0) is None
    assert parse_timestamp_usec(True) is None
    assert parse_timestamp_usec((1 << 64) - 1) is None


def test_parse_list_timers_json() -> None:
    """Valid JSON list from `systemctl list-timers --output=json` parses cleanly."""
    payload = """
    [
      {
        "next": 1700000000000000,
        "left": 5000000,
        "last": 1699913600000000,
        "passed": 1000000,
        "unit": "test-daily.timer",
        "activates": "test-daily.service"
      },
      {
        "next": null,
        "left": null,
        "last": null,
        "passed": null,
        "unit": "other.timer",
        "activates": null
      }
    ]
    """
    entries = parse_list_timers_json(payload)
    assert len(entries) == 2
    assert entries[0].unit == "test-daily.timer"
    assert entries[0].activates == "test-daily.service"
    assert entries[0].next_trigger == datetime(2023, 11, 14, 22, 13, 20, tzinfo=UTC)
    assert entries[1].unit == "other.timer"
    assert entries[1].next_trigger is None
    assert entries[1].last_trigger is None


def test_parse_list_timers_json_rejects_invalid_payload() -> None:
    """Malformed or non-list JSON payloads raise `SystemdError`."""
    with pytest.raises(SystemdError, match="Failed to parse"):
        parse_list_timers_json("{bad json")
    with pytest.raises(SystemdError, match="expected a list"):
        parse_list_timers_json("{}")


def test_parse_show_output() -> None:
    """Multi-unit `systemctl show` output splits blocks and extracts typed properties."""
    payload = (
        "Id=test-daily.timer\n"
        "LoadState=loaded\n"
        "ActiveState=active\n"
        "SubState=waiting\n"
        "UnitFileState=enabled\n"
        "Result=success\n"
        "\n"
        "Id=test-daily.service\n"
        "LoadState=loaded\n"
        "ActiveState=failed\n"
        "SubState=failed\n"
        "UnitFileState=static\n"
        "Result=exit-code\n"
        "ExecMainStatus=2\n"
    )
    states = parse_show_output(payload)
    assert set(states) == {"test-daily.timer", "test-daily.service"}
    assert states["test-daily.timer"].is_enabled is True
    assert states["test-daily.timer"].is_active is True
    assert states["test-daily.service"].result == "exit-code"
    assert states["test-daily.service"].exec_main_status == 2


def test_parse_show_output_handles_malformed_exec_status() -> None:
    """Malformed `ExecMainStatus` strings do not raise `ValueError`."""
    payload = "Id=weird.service\nLoadState=loaded\nExecMainStatus=--5\n"
    states = parse_show_output(payload)
    assert states["weird.service"].exec_main_status is None


def test_subprocess_client_commands_and_deduplication(monkeypatch: pytest.MonkeyPatch) -> None:
    """`SubprocessSystemdClient` builds expected `systemctl --user` commands and deduplicates units."""
    recorded: list[list[str]] = []

    def _fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        recorded.append(cmd)
        if "list-timers" in cmd:
            return subprocess.CompletedProcess(
                cmd, 0, stdout='[{"unit": "a.timer", "activates": "a.service"}]', stderr=""
            )
        if "show" in cmd:
            return subprocess.CompletedProcess(
                cmd, 0, stdout="Id=a.timer\nLoadState=loaded\nActiveState=active\n", stderr=""
            )
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    client = SubprocessSystemdClient()

    assert client.get_unit_states([]) == {}
    assert recorded == []

    timers = client.list_timers()
    assert len(timers) == 1
    assert timers[0].unit == "a.timer"

    states = client.get_unit_states(["a.timer", "a.timer"])
    assert "a.timer" in states
    assert recorded[-1][-1] == "a.timer"
    assert recorded[-1].count("a.timer") == 1

    client.daemon_reload()
    client.enable_and_start("a.timer")
    client.restart("a.timer")
    client.stop_and_disable("a.timer")
    client.start_unit("a.service", no_block=True)

    assert recorded[2] == ["systemctl", "--user", "daemon-reload"]
    assert recorded[3] == ["systemctl", "--user", "enable", "--now", "a.timer"]
    assert recorded[4] == ["systemctl", "--user", "restart", "a.timer"]
    assert recorded[5] == ["systemctl", "--user", "disable", "--now", "a.timer"]
    assert recorded[6] == ["systemctl", "--user", "start", "--no-block", "a.service"]


def test_subprocess_client_error_handling(monkeypatch: pytest.MonkeyPatch) -> None:
    """Non-zero exit codes and missing binaries are surfaced as `SystemdError`."""

    def _nonzero(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="Failed to connect to bus")

    monkeypatch.setattr(subprocess, "run", _nonzero)
    client = SubprocessSystemdClient()
    with pytest.raises(SystemdError, match="Failed to connect to bus"):
        client.daemon_reload()

    def _oserror(_cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        msg = "No such file or directory"
        raise FileNotFoundError(msg)

    monkeypatch.setattr(subprocess, "run", _oserror)
    with pytest.raises(SystemdError, match="Failed to execute"):
        client.daemon_reload()
    with pytest.raises(SystemdError, match="Failed to execute"):
        client.stream_logs("a.service")


def test_subprocess_client_stream_logs_and_ctrl_c(monkeypatch: pytest.MonkeyPatch) -> None:
    """`stream_logs` forwards flags, returns exit codes, and catches `KeyboardInterrupt` cleanly."""
    recorded: list[list[str]] = []

    def _ok(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        recorded.append(cmd)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "run", _ok)
    client = SubprocessSystemdClient()
    assert client.stream_logs("app-job.service", lines=20, follow=True) == 0
    assert recorded == [["journalctl", "--user", "-u", "app-job.service", "-n", "20", "-f"]]

    def _interrupt(_cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise KeyboardInterrupt

    monkeypatch.setattr(subprocess, "run", _interrupt)
    assert client.stream_logs("app-job.service", follow=True) == 0
