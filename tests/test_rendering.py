"""Unit tests for Rich terminal rendering helpers and table/plan outputs."""

from pathlib import Path
from datetime import UTC, datetime

from rich.console import Console

from systemd_user_cron.models import CronConfig, TaskConfig, TimerConfig
from systemd_user_cron.planner import (
    SyncState,
    ChangePlan,
    FileAction,
    FileChange,
    ApplyResult,
    StatusReport,
    OrphanUnitRow,
    TaskStatusRow,
    UnmanagedTimerRow,
)
from systemd_user_cron.systemd import UnitState, TimerEntry
from systemd_user_cron.rendering import (
    format_timestamp,
    format_sync_badge,
    format_task_flags,
    format_timer_state,
    render_change_plan,
    render_apply_result,
    render_config_table,
    render_status_report,
    format_relative_delta,
    format_service_result,
)


def _recording_console() -> Console:
    """Create a deterministic wide Rich console that captures plain output.

    Returns:
        Console: Recording console with markup enabled and no ANSI wrapping surprises.
    """
    return Console(record=True, width=160, force_terminal=False)


def test_format_relative_delta_ranges() -> None:
    """Relative time formatter covers seconds, minutes, hours, and days in both directions."""
    assert format_relative_delta(45) == "in 45s"
    assert format_relative_delta(-120) == "2m ago"
    assert format_relative_delta(125) == "in 2m 5s"
    assert format_relative_delta(7200) == "in 2h"
    assert format_relative_delta(-8100) == "2h 15m ago"
    assert format_relative_delta(86400) == "in 1d"
    assert format_relative_delta(-90000) == "1d 1h ago"


def test_format_timestamp_and_flags() -> None:
    """Timestamp and task-flag formatters handle unset defaults and rich options."""
    now = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
    later = datetime(2026, 12, 13, 14, 30, tzinfo=UTC)
    assert format_timestamp(None, now=now) == "-"
    assert "(in 2h 30m)" in format_timestamp(later, now=now)

    plain = TaskConfig(name="plain", command="/bin/true", schedule="daily")
    assert format_task_flags(plain) == "-"

    fancy = TaskConfig(
        name="fancy",
        command="echo hi && true",
        use_shell=True,
        requires_graphical_session=True,
        working_directory="/tmp",
        environment={"A": "1", "B": "2"},
        timer=TimerConfig(on_calendar="hourly", persistent=False, randomized_delay_sec="5m"),
    )
    assert format_task_flags(fancy) == "shell, gui, cwd, env(2), delay=5m, no-persist"


def test_state_and_result_badges() -> None:
    """Sync, timer, and service badge helpers classify every expected state."""
    assert format_sync_badge(SyncState.SYNCED).plain == "synced"
    assert format_sync_badge(SyncState.MODIFIED).plain == "drift"
    assert format_sync_badge(SyncState.NOT_DEPLOYED).plain == "not deployed"

    assert format_timer_state(UnitState(unit="a.timer")).plain == "not found"
    assert (
        format_timer_state(
            UnitState(unit="a.timer", load_state="loaded", active_state="active", unit_file_state="enabled")
        ).style
        == "green"
    )
    assert (
        format_timer_state(
            UnitState(unit="a.timer", load_state="loaded", active_state="failed", unit_file_state="enabled")
        ).style
        == "red"
    )
    assert (
        format_timer_state(
            UnitState(unit="a.timer", load_state="loaded", active_state="inactive", unit_file_state="disabled")
        ).style
        == "yellow"
    )

    assert format_service_result(None).plain == "-"
    assert (
        format_service_result(UnitState(unit="a.service", load_state="loaded", active_state="activating")).plain
        == "running"
    )
    assert format_service_result(UnitState(unit="a.service", load_state="loaded", result="")).plain == "-"
    assert format_service_result(UnitState(unit="a.service", load_state="loaded", result="success")).plain == "success"
    failed_code = format_service_result(
        UnitState(unit="a.service", load_state="loaded", result="exit-code", exec_main_status=2)
    )
    assert failed_code.plain == "exit-code (2)"
    assert failed_code.style == "red"
    failed_plain = format_service_result(UnitState(unit="a.service", load_state="loaded", result="timeout"))
    assert failed_plain.plain == "timeout"


def test_render_config_table_preserves_brackets_literally() -> None:
    """Commands containing Rich markup tags render verbatim without raising `MarkupError`."""
    config = CronConfig(
        task_prefix="demo-",
        scheduled_tasks=[
            TaskConfig(name="brackets", command="/usr/bin/echo [/red][bold]hello[/bold]", schedule="daily"),
        ],
    )
    console = _recording_console()
    render_config_table(config, console)
    output = console.export_text()
    assert "brackets" in output
    assert "[/red][bold]hello[/bold]" in output


def test_render_status_report_renders_tasks_orphans_and_unmanaged(tmp_path: Path) -> None:
    """`render_status_report` outputs managed, orphaned, and unmanaged tables."""
    now = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
    task = TaskConfig(name="report", command="/bin/true", schedule="daily")
    report = StatusReport(
        task_prefix="demo-",
        unit_dir=tmp_path,
        tasks=[
            TaskStatusRow(
                task=task,
                service_unit="demo-report.service",
                timer_unit="demo-report.timer",
                sync_state=SyncState.SYNCED,
                timer_state=UnitState(
                    unit="demo-report.timer",
                    load_state="loaded",
                    active_state="active",
                    unit_file_state="enabled",
                ),
                service_state=UnitState(
                    unit="demo-report.service",
                    load_state="loaded",
                    active_state="inactive",
                    result="exit-code",
                    exec_main_status=1,
                ),
                next_trigger=datetime(2026, 12, 13, 13, 0, tzinfo=UTC),
                last_trigger=datetime(2026, 12, 13, 11, 0, tzinfo=UTC),
            )
        ],
        orphans=[
            OrphanUnitRow(
                filename="demo-stale.timer",
                state=UnitState(
                    unit="demo-stale.timer",
                    load_state="loaded",
                    active_state="active",
                    unit_file_state="enabled",
                ),
            )
        ],
        unmanaged_timers=[
            UnmanagedTimerRow(
                entry=TimerEntry(
                    unit="other.timer",
                    activates="other.service",
                    next_trigger=datetime(2026, 12, 14, 12, 0, tzinfo=UTC),
                ),
                timer_state=UnitState(
                    unit="other.timer",
                    load_state="loaded",
                    active_state="active",
                    unit_file_state="enabled",
                ),
                service_state=UnitState(
                    unit="other.service",
                    load_state="loaded",
                    active_state="activating",
                ),
            )
        ],
    )
    console = _recording_console()
    render_status_report(report, console, now=now)
    output = console.export_text()
    assert "demo-stale.timer" in output
    assert "exit-code (1)" in output
    assert "other.timer" in output
    assert "running" in output


def test_render_change_plan_and_apply_result(tmp_path: Path) -> None:
    """`render_change_plan` and `render_apply_result` cover empty, dry-run, and mutated plans."""
    empty_plan = ChangePlan(
        unit_dir=tmp_path,
        file_changes=[],
        orphan_timers_to_disable=[],
        timers_to_enable_start=[],
        timers_to_restart=[],
    )
    console = _recording_console()
    render_change_plan(empty_plan, console)
    render_apply_result(ApplyResult(plan=empty_plan, applied=True, reloaded=False), console)
    empty_out = console.export_text()
    assert "No changes needed" in empty_out
    assert "No changes applied" in empty_out

    mutated_plan = ChangePlan(
        unit_dir=tmp_path,
        file_changes=[
            FileChange(
                filename="demo-a.timer",
                path=tmp_path / "demo-a.timer",
                action=FileAction.UPDATE,
                old_content="OnCalendar=daily\n",
                new_content="OnCalendar=hourly\n",
                diff="--- a/demo-a.timer\n+++ b/demo-a.timer\n@@ -1 +1 @@\n-OnCalendar=daily\n+OnCalendar=hourly\n",
            ),
            FileChange(
                filename="demo-old.timer",
                path=tmp_path / "demo-old.timer",
                action=FileAction.DELETE,
                old_content="[Unit]\n",
                new_content=None,
                diff="--- a/demo-old.timer\n+++ /dev/null\n@@ -1 +0,0 @@\n-[Unit]\n",
            ),
        ],
        orphan_timers_to_disable=["demo-old.timer"],
        timers_to_enable_start=["demo-b.timer"],
        timers_to_restart=["demo-a.timer"],
    )
    console2 = _recording_console()
    render_change_plan(mutated_plan, console2, show_diffs=True)
    render_apply_result(ApplyResult(plan=mutated_plan, applied=False, reloaded=False), console2)
    render_apply_result(ApplyResult(plan=mutated_plan, applied=True, reloaded=True), console2)
    mutated_out = console2.export_text()
    assert "demo-a.timer" in mutated_out
    assert "disable --now demo-old.timer" in mutated_out
    assert "daemon-reload" in mutated_out
    assert "Dry run (--check)" in mutated_out
    assert "0 created, 1 updated, 1 deleted, daemon reloaded, 1 enabled/started, 1 restarted" in mutated_out
