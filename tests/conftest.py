"""Shared pytest fixtures and fake systemd client for unit tests."""

from pathlib import Path
from dataclasses import field, dataclass
from collections.abc import Sequence

import pytest

from systemd_user_cron.systemd import UnitState, TimerEntry


@dataclass
class FakeSystemdClient:
    """In-memory fake implementing `SystemdClient` for isolated testing.

    Attributes:
        timers (list[TimerEntry]): Canned entries returned by `list_timers`.
        states (dict[str, UnitState]): Canned unit states returned by `get_unit_states`.
        calls (list[tuple[str, ...]]): Chronological log of mutating/action calls made.
        log_exit_code (int): Exit code returned by `stream_logs`.
    """

    timers: list[TimerEntry] = field(default_factory=list)
    states: dict[str, UnitState] = field(default_factory=dict)
    calls: list[tuple[str, ...]] = field(default_factory=list)
    log_exit_code: int = 0

    def list_timers(self) -> list[TimerEntry]:
        """Return configured fake timer entries.

        Returns:
            list[TimerEntry]: Fake timer list.
        """
        return list(self.timers)

    def get_unit_states(self, units: Sequence[str]) -> dict[str, UnitState]:
        """Return fake states for requested units, defaulting unknown units to `not-found`.

        Args:
            units (Sequence[str]): Unit filenames to inspect.

        Returns:
            dict[str, UnitState]: Mapping from unit filename to fake `UnitState`.
        """
        return {unit: self.states.get(unit, UnitState(unit=unit)) for unit in units}

    def daemon_reload(self) -> None:
        """Record a `daemon-reload` invocation."""
        self.calls.append(("daemon-reload",))

    def enable_and_start(self, unit: str) -> None:
        """Record `enable --now` and update in-memory unit state to enabled/active.

        Args:
            unit (str): Unit filename to enable and start.
        """
        self.calls.append(("enable-start", unit))
        self.states[unit] = UnitState(
            unit=unit,
            load_state="loaded",
            active_state="active",
            sub_state="waiting",
            unit_file_state="enabled",
            result="success",
        )

    def restart(self, unit: str) -> None:
        """Record a `restart` invocation.

        Args:
            unit (str): Unit filename to restart.
        """
        self.calls.append(("restart", unit))

    def stop_and_disable(self, unit: str) -> None:
        """Record `disable --now` and update in-memory unit state to disabled/inactive.

        Args:
            unit (str): Unit filename to stop and disable.
        """
        self.calls.append(("stop-disable", unit))
        self.states[unit] = UnitState(
            unit=unit,
            load_state="loaded",
            active_state="inactive",
            sub_state="dead",
            unit_file_state="disabled",
            result="success",
        )

    def start_unit(self, unit: str, *, no_block: bool = False) -> None:
        """Record a manual `start` invocation.

        Args:
            unit (str): Service unit filename.
            no_block (bool): Whether `--no-block` was requested.
        """
        self.calls.append(("start", unit, "no-block" if no_block else "block"))

    def stream_logs(self, unit: str, *, lines: int = 50, follow: bool = False) -> int:
        """Record a `logs` invocation and return `self.log_exit_code`.

        Args:
            unit (str): Service unit filename.
            lines (int): Number of requested lines.
            follow (bool): Whether follow mode was requested.

        Returns:
            int: Configured exit code.
        """
        self.calls.append(("logs", unit, str(lines), "follow" if follow else "no-follow"))
        return self.log_exit_code


@pytest.fixture
def fake_systemd() -> FakeSystemdClient:
    """Provide a fresh `FakeSystemdClient` per test.

    Returns:
        FakeSystemdClient: Empty in-memory fake client.
    """
    return FakeSystemdClient()


@pytest.fixture
def unit_dir(tmp_path: Path) -> Path:
    """Provide an isolated temporary directory mimicking `~/.config/systemd/user`.

    Args:
        tmp_path (Path): Pytest temporary directory fixture.

    Returns:
        Path: Created temporary unit directory.
    """
    directory = tmp_path / "systemd-user"
    directory.mkdir()
    return directory


@pytest.fixture
def sample_config_file(tmp_path: Path) -> Path:
    """Write a valid multi-task YAML config file into `tmp_path`.

    Args:
        tmp_path (Path): Pytest temporary directory fixture.

    Returns:
        Path: Path to the written YAML config file.
    """
    config_path = tmp_path / "config.yml"
    config_path.write_text(
        """\
---
task_prefix: "test-"
scheduled_tasks:
  - name: daily-report
    command: /usr/local/bin/report --flag
    schedule: "daily"
  - name: sync-docs
    working_directory: /tmp/work
    command: /usr/bin/rclone sync a b 2>> /tmp/err.log
    environment:
      LOG_LEVEL: info
      APP_ENV: prod
    use_shell: true
    requires_graphical_session: true
    timer:
      on_calendar: "Mon..Fri 09:00"
      persistent: false
    randomized_delay_sec: 45
""",
        encoding="utf-8",
    )
    return config_path
