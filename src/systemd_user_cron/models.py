"""Pydantic configuration and domain models for systemd-user-cron."""

import re
from typing import Any

from pydantic import Field, BaseModel, ConfigDict, ValidationInfo, field_validator, model_validator

DEFAULT_RANDOMIZED_DELAY_SEC = 30
DEFAULT_PERSISTENT = True

ENV_KEY_PATTERN = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*\Z")
NON_SHELL_COMMAND_PATTERN = re.compile(r"\A[^|&;<>()$`\r\n]+\Z")
UNIT_NAME_FRAGMENT_PATTERN = re.compile(r"\A[A-Za-z0-9:_@.\-]+\Z")

TimespanValue = int | str


def _validate_non_empty_str(value: str, field_name: str) -> str:
    """Ensure a string value is single-line and non-empty after stripping whitespace.

    Args:
        value (str): Raw string value to validate.
        field_name (str): Field name used in error messages.

    Returns:
        str: Original validated string.

    Raises:
        ValueError: If the string is empty, whitespace-only, or contains newline characters.
    """
    if not value.strip():
        msg = f"{field_name} must be a non-empty string."
        raise ValueError(msg)
    if "\n" in value or "\r" in value:
        msg = f"{field_name} must be a single-line string without newline characters."
        raise ValueError(msg)
    return value


def _validate_unit_name_fragment(value: str, field_name: str) -> str:
    """Validate a task name or prefix fragment used in systemd unit filenames.

    Args:
        value (str): Raw fragment value to validate.
        field_name (str): Field name used in error messages.

    Returns:
        str: Original validated fragment.

    Raises:
        ValueError: If empty, multiline, contains invalid unit characters, starts with `.`, or contains `..`.
    """
    _validate_non_empty_str(value, field_name)
    if not UNIT_NAME_FRAGMENT_PATTERN.fullmatch(value):
        msg = f"Invalid {field_name} '{value}'. Use only letters, digits, hyphens, underscores, dots, colons, or '@'."
        raise ValueError(msg)
    if value.startswith(".") or ".." in value:
        msg = f"Invalid {field_name} '{value}'. Must not start with '.' or contain '..'."
        raise ValueError(msg)
    return value


def _validate_timespan(value: Any, field_name: str) -> TimespanValue | None:
    """Validate a systemd timespan field accepting non-negative integers or non-empty strings.

    Args:
        value (Any): Raw value from YAML input.
        field_name (str): Field name used in error messages.

    Returns:
        TimespanValue | None: Validated integer or string value, or None.

    Raises:
        ValueError: If value is a boolean, negative integer, empty string, or unsupported type.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        msg = f"{field_name} must be an integer or string, not a boolean."
        raise ValueError(msg)  # noqa: TRY004  # Pydantic validators require ValueError
    if isinstance(value, int):
        if value < 0:
            msg = f"{field_name} must be non-negative."
            raise ValueError(msg)
        return value
    if isinstance(value, str):
        return _validate_non_empty_str(value, field_name)
    msg = f"{field_name} must be a non-negative integer or non-empty string."
    raise ValueError(msg)


class TimerConfig(BaseModel):
    """Advanced systemd timer configuration matching the YAML `timer` block."""

    model_config = ConfigDict(extra="forbid")

    on_calendar: str | None = None
    on_boot_sec: TimespanValue | None = None
    on_unit_active_sec: TimespanValue | None = None
    on_unit_inactive_sec: TimespanValue | None = None
    randomized_delay_sec: TimespanValue | None = None
    persistent: bool | None = None

    @field_validator("on_calendar")
    @classmethod
    def _check_on_calendar(cls, value: str | None) -> str | None:
        """Validate `on_calendar` is non-empty when supplied.

        Args:
            value (str | None): Calendar expression string or None.

        Returns:
            str | None: Validated calendar expression or None.
        """
        if value is None:
            return None
        return _validate_non_empty_str(value, "timer.on_calendar")

    @field_validator("on_boot_sec", "on_unit_active_sec", "on_unit_inactive_sec", "randomized_delay_sec", mode="before")
    @classmethod
    def _check_timespans(cls, value: Any, info: ValidationInfo) -> TimespanValue | None:
        """Validate monotonic timer and delay fields.

        Args:
            value (Any): Raw timespan value.
            info (ValidationInfo): Pydantic validation info containing `field_name`.

        Returns:
            TimespanValue | None: Validated timespan value or None.
        """
        field_name = f"timer.{info.field_name}"
        return _validate_timespan(value, field_name)

    @model_validator(mode="after")
    def _check_has_trigger(self) -> TimerConfig:
        """Ensure at least one systemd timer trigger is configured.

        Returns:
            TimerConfig: The validated timer configuration.

        Raises:
            ValueError: If no trigger field is specified.
        """
        if (
            self.on_calendar is None
            and self.on_boot_sec is None
            and self.on_unit_active_sec is None
            and self.on_unit_inactive_sec is None
        ):
            msg = (
                "timer must define at least one trigger "
                "(on_calendar, on_boot_sec, on_unit_active_sec, or on_unit_inactive_sec)."
            )
            raise ValueError(msg)
        return self


class TaskConfig(BaseModel):
    """Configuration for a single scheduled systemd service/timer pair."""

    model_config = ConfigDict(extra="forbid")

    name: str
    command: str
    working_directory: str | None = None
    environment: dict[str, str] | None = None
    use_shell: bool = False
    requires_graphical_session: bool = False
    schedule: str | None = None
    timer: TimerConfig | None = None
    randomized_delay_sec: TimespanValue | None = None

    @field_validator("name")
    @classmethod
    def _check_name(cls, value: str) -> str:
        """Validate task name is non-empty and safe for a systemd unit filename.

        Args:
            value (str): Task identifier.

        Returns:
            str: Validated task identifier.

        Raises:
            ValueError: If empty, multiline, or containing invalid unit-name characters.
        """
        return _validate_unit_name_fragment(value, "task name")

    @field_validator("command")
    @classmethod
    def _check_command(cls, value: str) -> str:
        """Validate command string is non-empty.

        Args:
            value (str): Command string to run.

        Returns:
            str: Validated command string.
        """
        return _validate_non_empty_str(value, "command")

    @field_validator("working_directory")
    @classmethod
    def _check_working_directory(cls, value: str | None) -> str | None:
        """Validate working_directory is non-empty when set.

        Args:
            value (str | None): Directory path string or None.

        Returns:
            str | None: Validated directory path string or None.
        """
        if value is None:
            return None
        return _validate_non_empty_str(value, "working_directory")

    @field_validator("schedule")
    @classmethod
    def _check_schedule(cls, value: str | None) -> str | None:
        """Validate schedule is non-empty when set.

        Args:
            value (str | None): Systemd OnCalendar expression or None.

        Returns:
            str | None: Validated schedule string or None.
        """
        if value is None:
            return None
        return _validate_non_empty_str(value, "schedule")

    @field_validator("randomized_delay_sec", mode="before")
    @classmethod
    def _check_randomized_delay_sec(cls, value: Any) -> TimespanValue | None:
        """Validate task-level randomized_delay_sec.

        Args:
            value (Any): Raw delay value.

        Returns:
            TimespanValue | None: Validated delay value or None.
        """
        return _validate_timespan(value, "randomized_delay_sec")

    @field_validator("environment", mode="before")
    @classmethod
    def _check_environment(cls, value: Any) -> dict[str, str] | None:
        """Validate environment mapping keys and coerce scalar non-null values to strings.

        Args:
            value (Any): Raw environment mapping from YAML.

        Returns:
            dict[str, str] | None: Validated mapping of environment variable names to string values.

        Raises:
            ValueError: If value is not a mapping, contains invalid keys, or has null/non-scalar values.
        """
        if value is None:
            return None
        if not isinstance(value, dict):
            msg = "environment must be a mapping of variable names to scalar values."
            raise ValueError(msg)  # noqa: TRY004  # Pydantic validators require ValueError

        normalized: dict[str, str] = {}
        for raw_key, raw_val in value.items():
            if not isinstance(raw_key, str) or not ENV_KEY_PATTERN.fullmatch(raw_key):
                msg = f"Invalid environment variable name '{raw_key}'. Keys must match ^[A-Za-z_][A-Za-z0-9_]*$."
                raise ValueError(msg)
            if raw_val is None or isinstance(raw_val, (dict, list)):
                msg = f"Invalid value for environment variable '{raw_key}': values cannot be null or collections."
                raise ValueError(msg)
            normalized[raw_key] = str(raw_val)
        return normalized

    @model_validator(mode="after")
    def _check_task_constraints(self) -> TaskConfig:
        """Validate cross-field rules for command syntax and scheduling.

        Returns:
            TaskConfig: The validated task configuration.

        Raises:
            ValueError: If shell syntax is used without `use_shell: true`, or if schedule/timer
                constraints are violated.
        """
        if not self.use_shell and not NON_SHELL_COMMAND_PATTERN.fullmatch(self.command):
            msg = (
                f"Invalid command for '{self.name}': non-shell command contains shell syntax. "
                "Set use_shell: true if shell syntax is intentional."
            )
            raise ValueError(msg)

        if self.schedule is not None and self.timer is not None:
            msg = f"Invalid timer config for '{self.name}': cannot use 'schedule' and 'timer' together."
            raise ValueError(msg)

        if self.schedule is None and self.timer is None:
            msg = f"Invalid timer config for '{self.name}': must specify either 'schedule' or 'timer'."
            raise ValueError(msg)

        if (
            self.randomized_delay_sec is not None
            and self.timer is not None
            and self.timer.randomized_delay_sec is not None
        ):
            msg = (
                f"Invalid timer config for '{self.name}': "
                "do not set 'randomized_delay_sec' at both task and timer levels."
            )
            raise ValueError(msg)

        return self

    @property
    def effective_on_calendar(self) -> str | None:
        """Return the effective OnCalendar expression, if any.

        Returns:
            str | None: The OnCalendar value from `timer.on_calendar` or `schedule`.
        """
        if self.timer is not None and self.timer.on_calendar is not None:
            return self.timer.on_calendar
        return self.schedule

    @property
    def effective_randomized_delay_sec(self) -> TimespanValue:
        """Return the effective RandomizedDelaySec setting with default applied.

        Returns:
            TimespanValue: Configured delay or default (30).
        """
        if self.randomized_delay_sec is not None:
            return self.randomized_delay_sec
        if self.timer is not None and self.timer.randomized_delay_sec is not None:
            return self.timer.randomized_delay_sec
        return DEFAULT_RANDOMIZED_DELAY_SEC

    @property
    def effective_persistent(self) -> bool:
        """Return the effective Persistent setting with default applied.

        Returns:
            bool: Configured persistence flag or default (True).
        """
        if self.timer is not None and self.timer.persistent is not None:
            return self.timer.persistent
        return DEFAULT_PERSISTENT

    def service_unit(self, task_prefix: str) -> str:
        """Return the full systemd `.service` unit filename for this task.

        Args:
            task_prefix (str): Unit prefix from top-level configuration.

        Returns:
            str: Service unit name, e.g. `my-cron-daily-report.service`.
        """
        return f"{task_prefix}{self.name}.service"

    def timer_unit(self, task_prefix: str) -> str:
        """Return the full systemd `.timer` unit filename for this task.

        Args:
            task_prefix (str): Unit prefix from top-level configuration.

        Returns:
            str: Timer unit name, e.g. `my-cron-daily-report.timer`.
        """
        return f"{task_prefix}{self.name}.timer"

    def schedule_summary(self) -> str:
        """Return a concise human-readable summary of all configured timer triggers.

        Returns:
            str: Trigger summary suitable for CLI tables.
        """
        parts: list[str] = []
        if self.effective_on_calendar is not None:
            parts.append(self.effective_on_calendar)
        if self.timer is not None:
            if self.timer.on_boot_sec is not None:
                parts.append(f"boot+{self.timer.on_boot_sec}")
            if self.timer.on_unit_active_sec is not None:
                parts.append(f"active+{self.timer.on_unit_active_sec}")
            if self.timer.on_unit_inactive_sec is not None:
                parts.append(f"inactive+{self.timer.on_unit_inactive_sec}")
        return ", ".join(parts)


class CronConfig(BaseModel):
    """Top-level configuration schema for systemd-user-cron."""

    model_config = ConfigDict(extra="forbid")

    task_prefix: str
    scheduled_tasks: list[TaskConfig] = Field(default_factory=list)

    @field_validator("task_prefix")
    @classmethod
    def _check_task_prefix(cls, value: str) -> str:
        """Validate task_prefix is non-empty and safe for systemd unit filenames.

        Args:
            value (str): Prefix string applied to all managed unit files.

        Returns:
            str: Validated prefix string.

        Raises:
            ValueError: If empty, multiline, or containing invalid unit-name characters.
        """
        return _validate_unit_name_fragment(value, "task_prefix")

    @model_validator(mode="after")
    def _check_unique_task_names(self) -> CronConfig:
        """Ensure all scheduled task names are unique within the configuration.

        Returns:
            CronConfig: The validated top-level configuration.

        Raises:
            ValueError: If duplicate task names are present.
        """
        seen: set[str] = set()
        duplicates: list[str] = []
        for task in self.scheduled_tasks:
            if task.name in seen and task.name not in duplicates:
                duplicates.append(task.name)
            seen.add(task.name)
        if duplicates:
            dup_list = ", ".join(duplicates)
            msg = f"Duplicate task names found in scheduled_tasks: {dup_list}"
            raise ValueError(msg)
        return self

    def expected_unit_files(self) -> set[str]:
        """Return the set of all expected `.service` and `.timer` filenames.

        Returns:
            set[str]: Set of unit filenames managed by this configuration.
        """
        expected: set[str] = set()
        for task in self.scheduled_tasks:
            expected.add(task.service_unit(self.task_prefix))
            expected.add(task.timer_unit(self.task_prefix))
        return expected

    def get_task(self, name: str) -> TaskConfig | None:
        """Look up a task by its short task name or full unit name.

        Args:
            name (str): Task name (e.g. `daily-report`) or full unit name
                (e.g. `example-daily-report.service` or `example-daily-report.timer`).

        Returns:
            TaskConfig | None: Matching task configuration, or None if not found.
        """
        for task in self.scheduled_tasks:
            if name in (
                task.name,
                task.service_unit(self.task_prefix),
                task.timer_unit(self.task_prefix),
                f"{self.task_prefix}{task.name}",
            ):
                return task
        return None
