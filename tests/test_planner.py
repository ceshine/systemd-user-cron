"""Unit tests for reconciliation planning, safe apply, orphan cleanup, and status reporting."""

from pathlib import Path
from datetime import UTC, datetime

import pytest

from tests.conftest import FakeSystemdClient
from systemd_user_cron.models import CronConfig, TaskConfig
from systemd_user_cron.planner import (
    SyncState,
    FileAction,
    apply_plan,
    plan_changes,
    collect_status,
    find_managed_files,
    _write_file_atomically,
)
from systemd_user_cron.systemd import UnitState, TimerEntry


def _make_config(prefix: str = "app-", tasks: list[TaskConfig] | None = None) -> CronConfig:
    """Build a small valid `CronConfig` helper.

    Args:
        prefix (str): Unit prefix.
        tasks (list[TaskConfig] | None): Task list (defaults to one daily task).

    Returns:
        CronConfig: Validated configuration model.
    """
    return CronConfig(
        task_prefix=prefix,
        scheduled_tasks=[TaskConfig(name="report", command="/bin/true", schedule="daily")] if tasks is None else tasks,
    )


def test_apply_check_mode_has_zero_side_effects(unit_dir: Path, fake_systemd: FakeSystemdClient) -> None:
    """Dry-run apply writes no files and makes no mutating systemd calls."""
    config = _make_config()
    plan = plan_changes(config, unit_dir, fake_systemd)
    assert plan.has_changes is True
    assert {c.action for c in plan.file_changes} == {FileAction.CREATE}

    result = apply_plan(plan, fake_systemd, check=True)
    assert result.applied is False
    assert result.reloaded is False
    assert list(unit_dir.iterdir()) == []
    assert fake_systemd.calls == []


def test_apply_is_idempotent_on_repeated_runs(unit_dir: Path, fake_systemd: FakeSystemdClient) -> None:
    """First apply writes files, reloads, and enables timer; second apply is a complete no-op."""
    config = _make_config()

    first_plan = plan_changes(config, unit_dir, fake_systemd)
    first_result = apply_plan(first_plan, fake_systemd)
    assert first_result.applied is True
    assert first_result.reloaded is True
    assert (unit_dir / "app-report.service").exists()
    assert (unit_dir / "app-report.timer").exists()
    assert fake_systemd.calls == [
        ("daemon-reload",),
        ("enable-start", "app-report.timer"),
    ]

    fake_systemd.calls.clear()
    second_plan = plan_changes(config, unit_dir, fake_systemd)
    assert second_plan.has_changes is False
    assert second_plan.needs_daemon_reload is False
    second_result = apply_plan(second_plan, fake_systemd)
    assert second_result.reloaded is False
    assert fake_systemd.calls == []


def test_orphan_cleanup_stops_disables_before_deleting_and_ignores_unrelated(
    unit_dir: Path,
    fake_systemd: FakeSystemdClient,
) -> None:
    """Orphaned `<prefix>*` timers are stopped/disabled before deletion; unrelated files stay untouched."""
    (unit_dir / "app-old.timer").write_text("[Unit]\nDescription=old\n", encoding="utf-8")
    (unit_dir / "app-old.service").write_text("[Unit]\nDescription=old\n", encoding="utf-8")
    (unit_dir / "unrelated-other.timer").write_text("[Unit]\nDescription=keep\n", encoding="utf-8")
    fake_systemd.states["app-old.timer"] = UnitState(
        unit="app-old.timer",
        load_state="loaded",
        active_state="active",
        unit_file_state="enabled",
    )

    config = _make_config()
    plan = plan_changes(config, unit_dir, fake_systemd)
    assert plan.orphan_timers_to_disable == ["app-old.timer"]
    assert {c.filename for c in plan.file_changes if c.action == FileAction.DELETE} == {
        "app-old.service",
        "app-old.timer",
    }

    result = apply_plan(plan, fake_systemd)
    assert result.reloaded is True
    assert not (unit_dir / "app-old.timer").exists()
    assert not (unit_dir / "app-old.service").exists()
    assert (unit_dir / "unrelated-other.timer").exists()
    assert fake_systemd.calls == [
        ("stop-disable", "app-old.timer"),
        ("daemon-reload",),
        ("enable-start", "app-report.timer"),
    ]


def test_modified_active_timer_reloads_and_restarts(unit_dir: Path, fake_systemd: FakeSystemdClient) -> None:
    """Updating a task schedule restarts the already-active timer after `daemon-reload`."""
    initial = _make_config(tasks=[TaskConfig(name="report", command="/bin/true", schedule="daily")])
    apply_plan(plan_changes(initial, unit_dir, fake_systemd), fake_systemd)
    fake_systemd.calls.clear()

    updated = _make_config(tasks=[TaskConfig(name="report", command="/bin/true", schedule="hourly")])
    plan = plan_changes(updated, unit_dir, fake_systemd)
    assert plan.needs_daemon_reload is True
    assert plan.timers_to_enable_start == []
    assert plan.timers_to_restart == ["app-report.timer"]

    result = apply_plan(plan, fake_systemd)
    assert result.reloaded is True
    assert fake_systemd.calls == [
        ("daemon-reload",),
        ("restart", "app-report.timer"),
    ]


def test_collect_status_reports_sync_drift_orphans_and_unmanaged(
    unit_dir: Path,
    fake_systemd: FakeSystemdClient,
) -> None:
    """`collect_status` accurately classifies synced, drifted, missing, orphaned, and unmanaged timers."""
    config = _make_config(
        tasks=[
            TaskConfig(name="synced", command="/bin/true", schedule="daily"),
            TaskConfig(name="drifted", command="/bin/true", schedule="hourly"),
            TaskConfig(name="missing", command="/bin/true", schedule="weekly"),
        ]
    )
    # Apply synced + drifted with older schedule, then rewrite drifted config
    initial = _make_config(
        tasks=[
            TaskConfig(name="synced", command="/bin/true", schedule="daily"),
            TaskConfig(name="drifted", command="/bin/true", schedule="daily"),
        ]
    )
    apply_plan(plan_changes(initial, unit_dir, fake_systemd), fake_systemd)
    (unit_dir / "app-orphan.timer").write_text("[Unit]\n", encoding="utf-8")

    next_dt = datetime(2026, 12, 14, 0, 0, tzinfo=UTC)
    fake_systemd.timers = [
        TimerEntry(unit="app-synced.timer", activates="app-synced.service", next_trigger=next_dt),
        TimerEntry(unit="external.timer", activates="external.service", next_trigger=next_dt),
    ]
    fake_systemd.states["app-synced.service"] = UnitState(
        unit="app-synced.service",
        load_state="loaded",
        active_state="inactive",
        result="success",
        exec_main_status=0,
    )

    report = collect_status(config, unit_dir, fake_systemd, include_unmanaged=True)
    by_name = {row.task.name: row for row in report.tasks}
    assert by_name["synced"].sync_state == SyncState.SYNCED
    assert by_name["synced"].next_trigger == next_dt
    assert by_name["drifted"].sync_state == SyncState.MODIFIED
    assert by_name["missing"].sync_state == SyncState.NOT_DEPLOYED
    assert [orphan.filename for orphan in report.orphans] == ["app-orphan.timer"]
    assert [row.entry.unit for row in report.unmanaged_timers] == ["external.timer"]


def test_find_managed_files_filters_suffixes_and_excludes_directories(unit_dir: Path, tmp_path: Path) -> None:
    """Only `.service`/`.timer` non-directory entries matching `task_prefix` are managed."""
    (unit_dir / "app-job.service").write_text("[Unit]\n", encoding="utf-8")
    (unit_dir / "app-job.timer").write_text("[Unit]\n", encoding="utf-8")
    (unit_dir / "app-job.service.bak").write_text("backup", encoding="utf-8")
    (unit_dir / "app-job.socket").write_text("socket", encoding="utf-8")
    (unit_dir / "app-job.service.d").mkdir()

    external_dir = tmp_path / "external-dir"
    external_dir.mkdir()
    (unit_dir / "app-dirlink.service").symlink_to(external_dir)
    (unit_dir / "app-broken.timer").symlink_to(tmp_path / "does-not-exist")

    found_names = [path.name for path in find_managed_files(unit_dir, "app-")]
    assert found_names == ["app-broken.timer", "app-job.service", "app-job.timer"]


def test_broken_symlinks_and_non_utf8_units_are_handled_safely(
    unit_dir: Path,
    tmp_path: Path,
    fake_systemd: FakeSystemdClient,
) -> None:
    """Broken symlinks and unreadable unit files are treated as drifted/deletable instead of crashing."""
    (unit_dir / "app-report.service").symlink_to(tmp_path / "missing-target")
    (unit_dir / "app-report.timer").write_bytes(b"\xff\xfe\x80")
    (unit_dir / "app-orphan.timer").symlink_to(tmp_path / "missing-orphan")

    config = _make_config()
    report = collect_status(config, unit_dir, fake_systemd)
    assert report.tasks[0].sync_state == SyncState.MODIFIED
    assert [orphan.filename for orphan in report.orphans] == ["app-orphan.timer"]

    plan = plan_changes(config, unit_dir, fake_systemd)
    actions = {c.filename: c.action for c in plan.file_changes}
    assert actions == {
        "app-orphan.timer": FileAction.DELETE,
        "app-report.service": FileAction.UPDATE,
        "app-report.timer": FileAction.UPDATE,
    }
    assert [c.filename for c in plan.file_changes] == sorted(c.filename for c in plan.file_changes)

    apply_plan(plan, fake_systemd)
    assert (unit_dir / "app-report.service").is_file()
    assert not (unit_dir / "app-report.service").is_symlink()
    assert not (unit_dir / "app-orphan.timer").exists()
    assert not (unit_dir / "app-orphan.timer").is_symlink()


def test_active_but_disabled_modified_timer_is_both_enabled_and_restarted(
    unit_dir: Path,
    fake_systemd: FakeSystemdClient,
) -> None:
    """A timer that is active yet disabled still gets restarted when its `.timer` file changes."""
    initial = _make_config(tasks=[TaskConfig(name="report", command="/bin/true", schedule="daily")])
    apply_plan(plan_changes(initial, unit_dir, fake_systemd), fake_systemd)
    fake_systemd.calls.clear()
    fake_systemd.states["app-report.timer"] = UnitState(
        unit="app-report.timer",
        load_state="loaded",
        active_state="active",
        sub_state="waiting",
        unit_file_state="disabled",
    )

    updated = _make_config(tasks=[TaskConfig(name="report", command="/bin/true", schedule="hourly")])
    plan = plan_changes(updated, unit_dir, fake_systemd)
    assert plan.timers_to_enable_start == ["app-report.timer"]
    assert plan.timers_to_restart == ["app-report.timer"]


def test_write_file_atomically_cleans_up_temp_file_on_error(
    unit_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Failed atomic writes remove their sibling temporary file without leaving residue."""
    target = unit_dir / "app-test.service"

    def _boom(_self: Path, _target: Path) -> Path:
        msg = "simulated replace failure"
        raise OSError(msg)

    monkeypatch.setattr(Path, "replace", _boom)

    with pytest.raises(OSError, match="simulated replace failure"):
        _write_file_atomically(target, "[Unit]\n")

    assert list(unit_dir.iterdir()) == []
