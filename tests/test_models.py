"""Unit tests for Pydantic configuration models and validation rules."""

import pytest
from pydantic import ValidationError

from systemd_user_cron.models import CronConfig, TaskConfig, TimerConfig


def test_valid_simple_schedule_defaults() -> None:
    """Simple schedule task populates expected defaults and helper properties."""
    task = TaskConfig(name="daily-job", command="/usr/bin/true", schedule="daily")
    assert task.effective_on_calendar == "daily"
    assert task.effective_randomized_delay_sec == 30
    assert task.effective_persistent is True
    assert task.service_unit("my-") == "my-daily-job.service"
    assert task.timer_unit("my-") == "my-daily-job.timer"
    assert task.schedule_summary() == "daily"


def test_valid_monotonic_timer_summary() -> None:
    """Monotonic timer triggers without OnCalendar validate and summarize properly."""
    task = TaskConfig(
        name="backup",
        command="/usr/local/bin/backup.sh",
        timer=TimerConfig(on_boot_sec=240, on_unit_active_sec="2h", on_unit_inactive_sec=1800, persistent=False),
        randomized_delay_sec=45,
    )
    assert task.effective_on_calendar is None
    assert task.effective_randomized_delay_sec == 45
    assert task.effective_persistent is False
    assert task.schedule_summary() == "boot+240, active+2h, inactive+1800"


@pytest.mark.parametrize(
    "bad_command",
    [
        "/usr/bin/foo | /usr/bin/bar",
        "/usr/bin/foo && /usr/bin/bar",
        "/usr/bin/foo; /usr/bin/bar",
        "/usr/bin/foo > /tmp/out",
        "/usr/bin/foo $(date)",
        "/usr/bin/foo `date`",
    ],
)
def test_non_shell_command_rejects_shell_syntax(bad_command: str) -> None:
    """Shell metacharacters are rejected unless `use_shell: true` is set."""
    with pytest.raises(ValidationError, match="shell syntax"):
        TaskConfig(name="bad", command=bad_command, schedule="daily")


def test_shell_command_allows_shell_syntax() -> None:
    """Shell metacharacters are allowed when `use_shell: true`."""
    task = TaskConfig(name="ok", command="/usr/bin/foo && echo $HOME >> /tmp/a.log", schedule="daily", use_shell=True)
    assert task.use_shell is True


def test_schedule_and_timer_mutually_exclusive() -> None:
    """Setting both `schedule` and `timer` raises a validation error."""
    with pytest.raises(ValidationError, match="cannot use 'schedule' and 'timer' together"):
        TaskConfig(
            name="both",
            command="/usr/bin/true",
            schedule="daily",
            timer=TimerConfig(on_boot_sec=60),
        )


def test_requires_either_schedule_or_timer() -> None:
    """Omitting both `schedule` and `timer` raises a validation error."""
    with pytest.raises(ValidationError, match="must specify either 'schedule' or 'timer'"):
        TaskConfig(name="neither", command="/usr/bin/true")


def test_timer_requires_at_least_one_trigger() -> None:
    """A `timer` block without any trigger fields raises a validation error."""
    with pytest.raises(ValidationError, match="at least one trigger"):
        TimerConfig(persistent=False, randomized_delay_sec=10)


def test_duplicate_randomized_delay_rejected() -> None:
    """Setting `randomized_delay_sec` at both task and timer levels is rejected."""
    with pytest.raises(ValidationError, match="both task and timer levels"):
        TaskConfig(
            name="dup-delay",
            command="/usr/bin/true",
            timer=TimerConfig(on_calendar="daily", randomized_delay_sec=15),
            randomized_delay_sec=30,
        )


def test_environment_validation_and_scalar_coercion() -> None:
    """Environment accepts valid keys and coerces scalar values while rejecting bad keys and nulls."""
    task = TaskConfig(
        name="env-ok",
        command="/usr/bin/true",
        schedule="daily",
        environment={"APP_ENV": "prod", "PORT": 8080, "ENABLED": True},
    )
    assert task.environment == {"APP_ENV": "prod", "PORT": "8080", "ENABLED": "True"}

    with pytest.raises(ValidationError, match="Invalid environment variable name"):
        TaskConfig(name="bad-key", command="/usr/bin/true", schedule="daily", environment={"1INVALID": "x"})

    with pytest.raises(ValidationError, match="cannot be null"):
        TaskConfig(
            name="null-val",
            command="/usr/bin/true",
            schedule="daily",
            environment={"FOO": None},
        )


def test_empty_prefix_and_duplicate_task_names_rejected() -> None:
    """Top-level config rejects blank prefix, invalid prefix characters, and duplicate task names."""
    with pytest.raises(ValidationError, match="non-empty"):
        CronConfig(task_prefix="   ", scheduled_tasks=[])

    with pytest.raises(ValidationError, match="Invalid task_prefix"):
        CronConfig(task_prefix="../bad-", scheduled_tasks=[])

    with pytest.raises(ValidationError, match="Duplicate task names"):
        CronConfig(
            task_prefix="ok-",
            scheduled_tasks=[
                TaskConfig(name="dup", command="/usr/bin/true", schedule="daily"),
                TaskConfig(name="dup", command="/usr/bin/false", schedule="hourly"),
            ],
        )


def test_boolean_rejected_for_timespan_fields() -> None:
    """Booleans are rejected for integer/string timespan fields."""
    with pytest.raises(ValidationError, match="not a boolean"):
        TimerConfig(on_boot_sec=True)


def test_extra_fields_forbidden() -> None:
    """Unknown YAML keys fail fast instead of being silently ignored."""
    with pytest.raises(ValidationError):
        TaskConfig.model_validate(
            {
                "name": "typo",
                "command": "/usr/bin/true",
                "schedule": "daily",
                "working_dir": "/tmp",
            }
        )


@pytest.mark.parametrize(
    "bad_prefix",
    [
        "foo\n",
        "foo\r",
        ".",
        "..",
        ".hidden-",
        "bad..prefix-",
    ],
)
def test_task_prefix_rejects_newlines_and_dot_prefixes(bad_prefix: str) -> None:
    """`task_prefix` rejects trailing/embedded newlines, leading dots, and `..`."""
    with pytest.raises(ValidationError):
        CronConfig(task_prefix=bad_prefix, scheduled_tasks=[])


@pytest.mark.parametrize(
    "bad_name",
    [
        "job\n",
        ".",
        "..",
        ".hidden",
        "bad..name",
    ],
)
def test_task_name_rejects_newlines_and_dot_prefixes(bad_name: str) -> None:
    """Task `name` rejects newlines, leading dots, and `..`, while allowing interior single dots."""
    with pytest.raises(ValidationError):
        TaskConfig(name=bad_name, command="/usr/bin/true", schedule="daily")


def test_task_name_allows_single_interior_dot() -> None:
    """Single interior dots remain valid in task names and prefixes."""
    cfg = CronConfig(
        task_prefix="my.app-",
        scheduled_tasks=[TaskConfig(name="backup.v2", command="/usr/bin/true", schedule="daily")],
    )
    assert cfg.scheduled_tasks[0].service_unit(cfg.task_prefix) == "my.app-backup.v2.service"


def test_multiline_injection_rejected_across_unit_fields() -> None:
    """Newlines are rejected in commands, schedules, paths, timespans, and env keys."""
    with pytest.raises(ValidationError, match="single-line"):
        TaskConfig(name="cmd-nl", command="/usr/bin/true\nExecStart=/bin/evil", schedule="daily")

    with pytest.raises(ValidationError, match="single-line"):
        TaskConfig(name="shell-nl", command="echo hi\nExecStart=/bin/evil", schedule="daily", use_shell=True)

    with pytest.raises(ValidationError, match="single-line"):
        TaskConfig(name="cwd-nl", command="/usr/bin/true", schedule="daily", working_directory="/tmp\nUser=root")

    with pytest.raises(ValidationError, match="single-line"):
        TaskConfig(name="sched-nl", command="/usr/bin/true", schedule="daily\nPersistent=no")

    with pytest.raises(ValidationError, match="single-line"):
        TimerConfig(on_calendar="daily\r\nOnBootSec=1")

    with pytest.raises(ValidationError, match="single-line"):
        TimerConfig(on_boot_sec="5m\nPersistent=no")

    with pytest.raises(ValidationError, match="Invalid environment variable name"):
        TaskConfig(name="env-nl", command="/usr/bin/true", schedule="daily", environment={"OK\n": "1"})
