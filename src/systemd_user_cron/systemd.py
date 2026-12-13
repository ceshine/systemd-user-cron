"""Injectable systemd and journalctl client interface and subprocess implementation."""

import json
import logging
import subprocess
from datetime import UTC, datetime
from dataclasses import dataclass
from typing import Any, Protocol
from collections.abc import Sequence

LOGGER = logging.getLogger(__name__)

SHOW_PROPERTIES = (
    "Id",
    "LoadState",
    "ActiveState",
    "SubState",
    "UnitFileState",
    "Result",
    "ExecMainStatus",
)


class SystemdError(Exception):
    """Raised when a `systemctl --user` or `journalctl --user` invocation fails."""


@dataclass(frozen=True)
class TimerEntry:
    """Summary entry from `systemctl --user list-timers --all --output=json`.

    Attributes:
        unit (str): Timer unit filename (e.g. `example-daily-report.timer`).
        activates (str | None): Target service unit filename, if known.
        next_trigger (datetime | None): Next scheduled UTC trigger time, if any.
        last_trigger (datetime | None): Last recorded UTC trigger time, if any.
    """

    unit: str
    activates: str | None = None
    next_trigger: datetime | None = None
    last_trigger: datetime | None = None


@dataclass(frozen=True)
class UnitState:
    """Live state of a systemd unit from `systemctl --user show`.

    Attributes:
        unit (str): Unit filename (e.g. `example-daily-report.timer`).
        load_state (str): Systemd `LoadState` (e.g. `loaded`, `not-found`).
        active_state (str): Systemd `ActiveState` (e.g. `active`, `inactive`, `failed`).
        sub_state (str): Systemd `SubState` (e.g. `waiting`, `dead`, `running`).
        unit_file_state (str): Systemd `UnitFileState` (e.g. `enabled`, `disabled`, `""`).
        result (str): Systemd `Result` (e.g. `success`, `exit-code`).
        exec_main_status (int | None): Last process exit status for service units, if available.
    """

    unit: str
    load_state: str = "not-found"
    active_state: str = "inactive"
    sub_state: str = "dead"
    unit_file_state: str = ""
    result: str = ""
    exec_main_status: int | None = None

    @property
    def is_enabled(self) -> bool:
        """Return whether the unit file state is enabled.

        Returns:
            bool: True if `unit_file_state == "enabled"`.
        """
        return self.unit_file_state == "enabled"

    @property
    def is_active(self) -> bool:
        """Return whether the unit is currently active.

        Returns:
            bool: True if `active_state == "active"`.
        """
        return self.active_state == "active"


class SystemdClient(Protocol):
    """Protocol abstracting `systemctl --user` and `journalctl --user` interactions."""

    def list_timers(self) -> list[TimerEntry]:
        """List all user timers known to systemd.

        Returns:
            list[TimerEntry]: Parsed user timer entries.
        """
        ...

    def get_unit_states(self, units: Sequence[str]) -> dict[str, UnitState]:
        """Fetch live systemd properties for one or more units.

        Args:
            units (Sequence[str]): Unit filenames to inspect.

        Returns:
            dict[str, UnitState]: Mapping from unit filename to parsed `UnitState`.
        """
        ...

    def daemon_reload(self) -> None:
        """Reload the user systemd manager configuration."""
        ...

    def enable_and_start(self, unit: str) -> None:
        """Enable and start a user unit.

        Args:
            unit (str): Unit filename to enable and start.
        """
        ...

    def restart(self, unit: str) -> None:
        """Restart an active user unit so updated definitions take effect immediately.

        Args:
            unit (str): Unit filename to restart.
        """
        ...

    def stop_and_disable(self, unit: str) -> None:
        """Stop and disable a user unit.

        Args:
            unit (str): Unit filename to stop and disable.
        """
        ...

    def start_unit(self, unit: str, *, no_block: bool = False) -> None:
        """Start a user service unit manually.

        Args:
            unit (str): Service unit filename to start.
            no_block (bool): When True, pass `--no-block` so systemd returns immediately.
        """
        ...

    def stream_logs(self, unit: str, *, lines: int = 50, follow: bool = False) -> int:
        """Stream `journalctl --user` logs for a unit directly to the terminal.

        Args:
            unit (str): Unit filename whose logs should be displayed.
            lines (int): Number of recent log lines to display.
            follow (bool): Whether to follow new log entries (`-f`).

        Returns:
            int: Exit code from `journalctl`.
        """
        ...


def parse_timestamp_usec(raw_value: Any) -> datetime | None:
    """Convert a systemd JSON microsecond UTC timestamp into an aware `datetime`.

    Args:
        raw_value (Any): Integer microseconds since Unix epoch, or None.

    Returns:
        datetime | None: UTC datetime, or None if unset, non-positive, or out of range.
    """
    if not isinstance(raw_value, int) or isinstance(raw_value, bool) or raw_value <= 0:
        return None
    try:
        return datetime.fromtimestamp(raw_value / 1_000_000, tz=UTC)
    except OverflowError, OSError, ValueError:
        return None


def parse_list_timers_json(payload: str) -> list[TimerEntry]:
    """Parse JSON output from `systemctl --user list-timers --all --output=json`.

    Args:
        payload (str): Raw stdout JSON string.

    Returns:
        list[TimerEntry]: Parsed timer entries.

    Raises:
        SystemdError: If the payload is not valid JSON or not a list of objects.
    """
    stripped = payload.strip()
    if not stripped:
        return []
    try:
        data: Any = json.loads(stripped)
    except json.JSONDecodeError as exc:
        msg = f"Failed to parse `systemctl list-timers` JSON output: {exc}"
        raise SystemdError(msg) from exc

    if not isinstance(data, list):
        msg = "Unexpected `systemctl list-timers` JSON payload: expected a list."
        raise SystemdError(msg)

    entries: list[TimerEntry] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        unit = item.get("unit")
        if not isinstance(unit, str) or not unit:
            continue
        activates = item.get("activates")
        entries.append(
            TimerEntry(
                unit=unit,
                activates=activates if isinstance(activates, str) and activates else None,
                next_trigger=parse_timestamp_usec(item.get("next")),
                last_trigger=parse_timestamp_usec(item.get("last")),
            )
        )
    return entries


def parse_show_output(payload: str) -> dict[str, UnitState]:
    """Parse `Key=Value` blocks produced by `systemctl --user show`.

    Args:
        payload (str): Raw stdout from `systemctl --user show`.

    Returns:
        dict[str, UnitState]: Mapping from unit `Id` to parsed `UnitState`.
    """
    states: dict[str, UnitState] = {}
    blocks = [block.strip() for block in payload.strip().split("\n\n") if block.strip()]
    for block in blocks:
        props: dict[str, str] = {}
        for line in block.splitlines():
            if "=" not in line:
                continue
            key, value = line.split("=", 1)
            props[key] = value
        unit_id = props.get("Id", "").strip()
        if not unit_id:
            continue

        exec_status_raw = props.get("ExecMainStatus", "").strip()
        exec_status: int | None = None
        if exec_status_raw:
            try:
                exec_status = int(exec_status_raw)
            except ValueError:
                exec_status = None

        states[unit_id] = UnitState(
            unit=unit_id,
            load_state=props.get("LoadState", "not-found"),
            active_state=props.get("ActiveState", "inactive"),
            sub_state=props.get("SubState", "dead"),
            unit_file_state=props.get("UnitFileState", ""),
            result=props.get("Result", ""),
            exec_main_status=exec_status,
        )
    return states


class SubprocessSystemdClient:
    """Default `SystemdClient` invoking `systemctl --user` and `journalctl --user`."""

    def __init__(
        self,
        *,
        systemctl_bin: str = "systemctl",
        journalctl_bin: str = "journalctl",
    ) -> None:
        """Initialize the subprocess-backed systemd client.

        Args:
            systemctl_bin (str): Path or executable name for `systemctl`.
            journalctl_bin (str): Path or executable name for `journalctl`.
        """
        self._systemctl = systemctl_bin
        self._journalctl = journalctl_bin

    def _run_systemctl(self, args: Sequence[str]) -> str:
        """Execute a `systemctl --user` command and return stdout.

        Args:
            args (Sequence[str]): Subcommand and arguments passed after `systemctl --user`.

        Returns:
            str: Standard output from `systemctl`.

        Raises:
            SystemdError: If the command is not found or exits with a non-zero code.
        """
        cmd = [self._systemctl, "--user", *args]
        LOGGER.debug("Running systemd command: %s", " ".join(cmd))
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, check=False)
        except OSError as exc:
            msg = f"Failed to execute '{cmd[0]}': {exc}"
            raise SystemdError(msg) from exc

        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip() or f"exit status {result.returncode}"
            msg = f"Command `{' '.join(cmd)}` failed: {detail}"
            raise SystemdError(msg)
        return result.stdout

    def list_timers(self) -> list[TimerEntry]:
        """List all user timers via `systemctl --user list-timers --all --output=json`.

        Returns:
            list[TimerEntry]: Parsed user timer entries.
        """
        stdout = self._run_systemctl(["list-timers", "--all", "--no-pager", "--output=json"])
        return parse_list_timers_json(stdout)

    def get_unit_states(self, units: Sequence[str]) -> dict[str, UnitState]:
        """Inspect multiple units in a single `systemctl --user show` call.

        Args:
            units (Sequence[str]): Unit filenames to query.

        Returns:
            dict[str, UnitState]: Mapping from unit filename to `UnitState`.
        """
        unique_units = list(dict.fromkeys(units))
        if not unique_units:
            return {}
        prop_arg = f"--property={','.join(SHOW_PROPERTIES)}"
        stdout = self._run_systemctl(["show", "--no-pager", prop_arg, *unique_units])
        return parse_show_output(stdout)

    def daemon_reload(self) -> None:
        """Reload the user systemd daemon."""
        self._run_systemctl(["daemon-reload"])

    def enable_and_start(self, unit: str) -> None:
        """Enable and start a user unit via `systemctl --user enable --now`.

        Args:
            unit (str): Unit filename to enable and start.
        """
        self._run_systemctl(["enable", "--now", unit])

    def restart(self, unit: str) -> None:
        """Restart a user unit via `systemctl --user restart`.

        Args:
            unit (str): Unit filename to restart.
        """
        self._run_systemctl(["restart", unit])

    def stop_and_disable(self, unit: str) -> None:
        """Stop and disable a user unit via `systemctl --user disable --now`.

        Args:
            unit (str): Unit filename to stop and disable.
        """
        self._run_systemctl(["disable", "--now", unit])

    def start_unit(self, unit: str, *, no_block: bool = False) -> None:
        """Start a user unit via `systemctl --user start`.

        Args:
            unit (str): Service unit filename to start.
            no_block (bool): Whether to pass `--no-block`.
        """
        args = ["start"]
        if no_block:
            args.append("--no-block")
        args.append(unit)
        self._run_systemctl(args)

    def stream_logs(self, unit: str, *, lines: int = 50, follow: bool = False) -> int:
        """Invoke `journalctl --user` attached to the active terminal.

        Args:
            unit (str): Unit filename whose logs to view.
            lines (int): Number of recent log lines to show.
            follow (bool): Whether to pass `-f` to stream new logs.

        Returns:
            int: Process exit code returned by `journalctl`, or `0` if interrupted via `Ctrl-C`.

        Raises:
            SystemdError: If `journalctl` cannot be executed.
        """
        cmd = [self._journalctl, "--user", "-u", unit, "-n", str(lines)]
        if follow:
            cmd.append("-f")
        LOGGER.debug("Running journalctl command: %s", " ".join(cmd))
        try:
            result = subprocess.run(cmd, check=False)
        except KeyboardInterrupt:
            return 0
        except OSError as exc:
            msg = f"Failed to execute '{cmd[0]}': {exc}"
            raise SystemdError(msg) from exc
        return result.returncode
