"""Reconciliation planning, dry-run diffing, safe apply, and status aggregation."""

import difflib
import logging
import tempfile
from enum import StrEnum
from pathlib import Path
from datetime import datetime
from dataclasses import dataclass

from systemd_user_cron.models import CronConfig, TaskConfig
from systemd_user_cron.systemd import UnitState, TimerEntry, SystemdClient
from systemd_user_cron.renderer import UnitRenderer

LOGGER = logging.getLogger(__name__)
MANAGED_UNIT_SUFFIXES = (".service", ".timer")


def default_systemd_user_dir() -> Path:
    """Return the default user systemd unit directory (`~/.config/systemd/user`).

    Returns:
        Path: Path to the user systemd directory.
    """
    return Path.home() / ".config" / "systemd" / "user"


class FileAction(StrEnum):
    """Planned filesystem action for a managed unit file."""

    CREATE = "create"
    UPDATE = "update"
    DELETE = "delete"
    UNCHANGED = "unchanged"


class SyncState(StrEnum):
    """Synchronization status between config and unit files on disk."""

    SYNCED = "synced"
    MODIFIED = "modified"
    NOT_DEPLOYED = "not_deployed"


@dataclass(frozen=True)
class FileChange:
    """Planned change to a single unit file under the systemd user directory.

    Attributes:
        filename (str): Unit filename (e.g. `example-daily-report.service`).
        path (Path): Full path on disk.
        action (FileAction): Whether the file will be created, updated, deleted, or untouched.
        old_content (str | None): Existing content on disk, if present.
        new_content (str | None): Desired rendered content, or None for deletions.
        diff (str): Unified diff between `old_content` and `new_content` (empty if unchanged).
    """

    filename: str
    path: Path
    action: FileAction
    old_content: str | None
    new_content: str | None
    diff: str


@dataclass(frozen=True)
class ChangePlan:
    """Complete reconciliation plan computed without modifying disk or systemd.

    Attributes:
        unit_dir (Path): Target systemd user unit directory.
        file_changes (list[FileChange]): Planned unit file operations (sorted by filename).
        orphan_timers_to_disable (list[str]): Orphaned `.timer` units to stop and disable before removal.
        timers_to_enable_start (list[str]): Desired `.timer` units that are not yet enabled and active.
        timers_to_restart (list[str]): Active desired `.timer` units whose `.timer` file changed.
    """

    unit_dir: Path
    file_changes: list[FileChange]
    orphan_timers_to_disable: list[str]
    timers_to_enable_start: list[str]
    timers_to_restart: list[str]

    @property
    def mutated_files(self) -> list[FileChange]:
        """Return only file entries that create, update, or delete files.

        Returns:
            list[FileChange]: Filtered list of non-unchanged file changes.
        """
        return [change for change in self.file_changes if change.action != FileAction.UNCHANGED]

    @property
    def needs_daemon_reload(self) -> bool:
        """Return whether `systemctl --user daemon-reload` is required.

        Returns:
            bool: True if any unit file is created, updated, or deleted.
        """
        return bool(self.mutated_files)

    @property
    def has_changes(self) -> bool:
        """Return whether any filesystem or systemd action is required.

        Returns:
            bool: True if any file change or timer state transition is planned.
        """
        return bool(
            self.mutated_files or self.orphan_timers_to_disable or self.timers_to_enable_start or self.timers_to_restart
        )


@dataclass(frozen=True)
class ApplyResult:
    """Result summary from executing (or dry-running) a `ChangePlan`.

    Attributes:
        plan (ChangePlan): The plan that was evaluated.
        applied (bool): True if changes were actually applied; False in check mode.
        reloaded (bool): True if `daemon-reload` was invoked.
    """

    plan: ChangePlan
    applied: bool
    reloaded: bool


@dataclass(frozen=True)
class TaskStatusRow:
    """Joined configuration, disk, and live systemd status for one configured task.

    Attributes:
        task (TaskConfig): Configured task model.
        service_unit (str): Service unit filename.
        timer_unit (str): Timer unit filename.
        sync_state (SyncState): Whether disk unit files match rendered config.
        timer_state (UnitState): Live systemd state of the `.timer` unit.
        service_state (UnitState): Live systemd state of the `.service` unit.
        next_trigger (datetime | None): Next scheduled UTC trigger time, if any.
        last_trigger (datetime | None): Last recorded UTC trigger time, if any.
    """

    task: TaskConfig
    service_unit: str
    timer_unit: str
    sync_state: SyncState
    timer_state: UnitState
    service_state: UnitState
    next_trigger: datetime | None
    last_trigger: datetime | None


@dataclass(frozen=True)
class OrphanUnitRow:
    """An orphaned `<task_prefix>*` unit file present on disk but absent from config.

    Attributes:
        filename (str): Orphaned unit filename.
        state (UnitState): Live systemd state for the orphaned unit.
    """

    filename: str
    state: UnitState


@dataclass(frozen=True)
class UnmanagedTimerRow:
    """A live user timer that does not belong to the configured `task_prefix`.

    Attributes:
        entry (TimerEntry): Entry from `systemctl --user list-timers`.
        timer_state (UnitState): Live systemd state for the timer unit.
        service_state (UnitState | None): Live systemd state for the activated service, if known.
    """

    entry: TimerEntry
    timer_state: UnitState
    service_state: UnitState | None


@dataclass(frozen=True)
class StatusReport:
    """Aggregated status comparison between config, disk units, and live systemd state.

    Attributes:
        task_prefix (str): Active configuration `task_prefix`.
        unit_dir (Path): Inspected systemd user directory.
        tasks (list[TaskStatusRow]): Status rows for all configured tasks.
        orphans (list[OrphanUnitRow]): Orphaned `<task_prefix>*` files on disk.
        unmanaged_timers (list[UnmanagedTimerRow]): Non-managed live user timers (populated when requested).
    """

    task_prefix: str
    unit_dir: Path
    tasks: list[TaskStatusRow]
    orphans: list[OrphanUnitRow]
    unmanaged_timers: list[UnmanagedTimerRow]


def build_unified_diff(filename: str, old_content: str | None, new_content: str | None) -> str:
    """Build a unified diff between old and new unit file contents.

    Args:
        filename (str): Unit filename used in diff headers.
        old_content (str | None): Previous content on disk, or None if newly created.
        new_content (str | None): Desired content, or None if being deleted.

    Returns:
        str: Unified diff text, or an empty string if contents are identical.
    """
    if old_content == new_content:
        return ""
    old_lines = [] if old_content is None else old_content.splitlines(keepends=True)
    new_lines = [] if new_content is None else new_content.splitlines(keepends=True)
    from_label = "/dev/null" if old_content is None else f"a/{filename}"
    to_label = "/dev/null" if new_content is None else f"b/{filename}"
    return "".join(difflib.unified_diff(old_lines, new_lines, fromfile=from_label, tofile=to_label))


def _read_unit_text(path: Path) -> str | None:
    """Safely read a unit file as UTF-8 text, returning None if unreadable or broken.

    Args:
        path (Path): Path to an existing unit file or symlink.

    Returns:
        str | None: File contents, or None if the target is missing, unreadable, or invalid UTF-8.
    """
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        LOGGER.warning("Unable to read existing unit file %s: %s", path, exc)
        return None


def find_managed_files(unit_dir: Path, task_prefix: str) -> list[Path]:
    """Find managed `.service` and `.timer` unit files in `unit_dir` starting with `task_prefix`.

    Only non-directory entries directly inside `unit_dir` (not subdirectories or symlinks
    to directories such as `timers.target.wants/` or `.service.d` drop-ins) with `.service`
    or `.timer` suffixes are returned, scoping orphan management strictly to managed units.

    Args:
        unit_dir (Path): Systemd user directory to scan.
        task_prefix (str): Managed prefix from configuration.

    Returns:
        list[Path]: Sorted list of matching unit file paths.
    """
    if not unit_dir.exists():
        return []
    matches = [
        entry
        for entry in unit_dir.iterdir()
        if entry.name.startswith(task_prefix)
        and entry.name.endswith(MANAGED_UNIT_SUFFIXES)
        and not entry.is_dir()
        and (entry.is_file() or entry.is_symlink())
    ]
    return sorted(matches, key=lambda path: path.name)


def plan_changes(
    config: CronConfig,
    unit_dir: Path,
    systemd_client: SystemdClient,
    renderer: UnitRenderer | None = None,
) -> ChangePlan:
    """Compute the full set of unit file and systemd actions needed to converge state.

    Performs zero writes and zero systemd mutations.

    Args:
        config (CronConfig): Validated task configuration.
        unit_dir (Path): Target systemd user unit directory.
        systemd_client (SystemdClient): Systemd client used to inspect current unit states.
        renderer (UnitRenderer | None): Optional renderer (defaults to a fresh `UnitRenderer`).

    Returns:
        ChangePlan: Reconciliation plan detailing file diffs, orphan cleanups, and timer transitions.
    """
    unit_renderer = UnitRenderer() if renderer is None else renderer
    desired_units = unit_renderer.render_all(config)
    existing_paths = {path.name: path for path in find_managed_files(unit_dir, config.task_prefix)}

    file_changes: list[FileChange] = []
    changed_timer_files: set[str] = set()

    for filename in sorted(desired_units):
        desired_content = desired_units[filename]
        target_path = unit_dir / filename
        if filename in existing_paths:
            current_content = _read_unit_text(existing_paths[filename])
            if current_content == desired_content:
                action = FileAction.UNCHANGED
                diff = ""
            else:
                action = FileAction.UPDATE
                diff = build_unified_diff(filename, current_content, desired_content)
                if filename.endswith(".timer"):
                    changed_timer_files.add(filename)
            file_changes.append(
                FileChange(
                    filename=filename,
                    path=target_path,
                    action=action,
                    old_content=current_content,
                    new_content=desired_content,
                    diff=diff,
                )
            )
        else:
            diff = build_unified_diff(filename, None, desired_content)
            file_changes.append(
                FileChange(
                    filename=filename,
                    path=target_path,
                    action=FileAction.CREATE,
                    old_content=None,
                    new_content=desired_content,
                    diff=diff,
                )
            )

    orphan_names = sorted(name for name in existing_paths if name not in desired_units)
    for orphan_name in orphan_names:
        orphan_path = existing_paths[orphan_name]
        old_content = _read_unit_text(orphan_path)
        diff = build_unified_diff(orphan_name, old_content, None)
        file_changes.append(
            FileChange(
                filename=orphan_name,
                path=orphan_path,
                action=FileAction.DELETE,
                old_content=old_content,
                new_content=None,
                diff=diff,
            )
        )

    file_changes.sort(key=lambda change: change.filename)

    orphan_timers = [name for name in orphan_names if name.endswith(".timer")]
    desired_timers = [task.timer_unit(config.task_prefix) for task in config.scheduled_tasks]

    live_states = systemd_client.get_unit_states([*desired_timers, *orphan_timers])

    orphan_timers_to_disable: list[str] = []
    for timer_name in orphan_timers:
        state = live_states.get(timer_name)
        if state is None or state.is_active or state.is_enabled or state.load_state == "loaded":
            orphan_timers_to_disable.append(timer_name)

    timers_to_enable_start: list[str] = []
    timers_to_restart: list[str] = []
    for timer_name in desired_timers:
        state = live_states.get(timer_name)
        if state is None or not state.is_enabled or not state.is_active:
            timers_to_enable_start.append(timer_name)
        if state is not None and state.is_active and timer_name in changed_timer_files:
            timers_to_restart.append(timer_name)

    return ChangePlan(
        unit_dir=unit_dir,
        file_changes=file_changes,
        orphan_timers_to_disable=orphan_timers_to_disable,
        timers_to_enable_start=timers_to_enable_start,
        timers_to_restart=timers_to_restart,
    )


def _write_file_atomically(path: Path, content: str) -> None:
    """Write text to a file via a unique sibling temporary file and atomic rename.

    Args:
        path (Path): Destination file path.
        content (str): UTF-8 file contents to write.
    """
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(content)
        tmp_path.replace(path)
    except BaseException:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise


def apply_plan(
    plan: ChangePlan,
    systemd_client: SystemdClient,
    *,
    check: bool = False,
) -> ApplyResult:
    """Execute a computed `ChangePlan` (or simulate it with zero side effects when `check=True`).

    Execution order:
    1. Write created and updated unit files.
    2. Stop and disable orphaned `.timer` units before removing their files.
    3. Delete orphaned unit files.
    4. Run `systemctl --user daemon-reload` only if any unit files changed.
    5. Enable and start desired timers; restart active timers whose `.timer` file changed.

    Args:
        plan (ChangePlan): Plan produced by `plan_changes`.
        systemd_client (SystemdClient): Systemd client for unit mutations.
        check (bool): When True, perform no filesystem writes or systemd commands.

    Returns:
        ApplyResult: Execution summary.
    """
    if check or not plan.has_changes:
        return ApplyResult(plan=plan, applied=not check, reloaded=False)

    plan.unit_dir.mkdir(parents=True, exist_ok=True)

    for change in plan.file_changes:
        if change.action in (FileAction.CREATE, FileAction.UPDATE) and change.new_content is not None:
            LOGGER.info("%s unit file: %s", change.action.value, change.path)
            _write_file_atomically(change.path, change.new_content)

    for timer_name in plan.orphan_timers_to_disable:
        LOGGER.info("Stopping and disabling orphaned timer: %s", timer_name)
        systemd_client.stop_and_disable(timer_name)

    for change in plan.file_changes:
        if change.action == FileAction.DELETE:
            LOGGER.info("Removing orphaned unit file: %s", change.path)
            change.path.unlink(missing_ok=True)

    reloaded = False
    if plan.needs_daemon_reload:
        LOGGER.info("Reloading user systemd daemon")
        systemd_client.daemon_reload()
        reloaded = True

    for timer_name in plan.timers_to_enable_start:
        LOGGER.info("Enabling and starting timer: %s", timer_name)
        systemd_client.enable_and_start(timer_name)

    for timer_name in plan.timers_to_restart:
        LOGGER.info("Restarting updated timer: %s", timer_name)
        systemd_client.restart(timer_name)

    return ApplyResult(plan=plan, applied=True, reloaded=reloaded)


def collect_status(
    config: CronConfig,
    unit_dir: Path,
    systemd_client: SystemdClient,
    renderer: UnitRenderer | None = None,
    *,
    include_unmanaged: bool = False,
) -> StatusReport:
    """Compare configured tasks against disk unit files and live `systemd --user` state.

    Args:
        config (CronConfig): Validated task configuration.
        unit_dir (Path): Systemd user directory containing managed unit files.
        systemd_client (SystemdClient): Systemd client for live timer and unit queries.
        renderer (UnitRenderer | None): Optional renderer (defaults to a fresh `UnitRenderer`).
        include_unmanaged (bool): When True, also include non-managed live user timers.

    Returns:
        StatusReport: Structured status report for rendering tables.
    """
    unit_renderer = UnitRenderer() if renderer is None else renderer
    desired_units = unit_renderer.render_all(config)
    existing_paths = {path.name: path for path in find_managed_files(unit_dir, config.task_prefix)}

    timer_entries = systemd_client.list_timers()
    timers_by_unit = {entry.unit: entry for entry in timer_entries}

    orphan_names = sorted(name for name in existing_paths if name not in desired_units)

    units_to_inspect: list[str] = []
    for task in config.scheduled_tasks:
        units_to_inspect.append(task.timer_unit(config.task_prefix))
        units_to_inspect.append(task.service_unit(config.task_prefix))
    units_to_inspect.extend(orphan_names)

    unmanaged_entries: list[TimerEntry] = []
    if include_unmanaged:
        managed_timer_names = {task.timer_unit(config.task_prefix) for task in config.scheduled_tasks} | {
            name for name in orphan_names if name.endswith(".timer")
        }
        for entry in sorted(timer_entries, key=lambda item: item.unit):
            if entry.unit not in managed_timer_names:
                unmanaged_entries.append(entry)
                units_to_inspect.append(entry.unit)
                if entry.activates is not None:
                    units_to_inspect.append(entry.activates)

    unit_states = systemd_client.get_unit_states(units_to_inspect)

    task_rows: list[TaskStatusRow] = []
    for task in config.scheduled_tasks:
        service_name = task.service_unit(config.task_prefix)
        timer_name = task.timer_unit(config.task_prefix)

        sync_state = _compute_sync_state(
            service_name=service_name,
            timer_name=timer_name,
            desired_units=desired_units,
            existing_paths=existing_paths,
        )
        timer_entry = timers_by_unit.get(timer_name)
        task_rows.append(
            TaskStatusRow(
                task=task,
                service_unit=service_name,
                timer_unit=timer_name,
                sync_state=sync_state,
                timer_state=unit_states.get(timer_name, UnitState(unit=timer_name)),
                service_state=unit_states.get(service_name, UnitState(unit=service_name)),
                next_trigger=None if timer_entry is None else timer_entry.next_trigger,
                last_trigger=None if timer_entry is None else timer_entry.last_trigger,
            )
        )

    orphan_rows = [
        OrphanUnitRow(filename=name, state=unit_states.get(name, UnitState(unit=name))) for name in orphan_names
    ]

    unmanaged_rows = [
        UnmanagedTimerRow(
            entry=entry,
            timer_state=unit_states.get(entry.unit, UnitState(unit=entry.unit)),
            service_state=None
            if entry.activates is None
            else unit_states.get(entry.activates, UnitState(unit=entry.activates)),
        )
        for entry in unmanaged_entries
    ]

    return StatusReport(
        task_prefix=config.task_prefix,
        unit_dir=unit_dir,
        tasks=task_rows,
        orphans=orphan_rows,
        unmanaged_timers=unmanaged_rows,
    )


def _compute_sync_state(
    *,
    service_name: str,
    timer_name: str,
    desired_units: dict[str, str],
    existing_paths: dict[str, Path],
) -> SyncState:
    """Determine whether a task's rendered unit files match what is on disk.

    Args:
        service_name (str): Expected `.service` filename.
        timer_name (str): Expected `.timer` filename.
        desired_units (dict[str, str]): Rendered contents keyed by unit filename.
        existing_paths (dict[str, Path]): Existing unit files on disk keyed by filename.

    Returns:
        SyncState: `NOT_DEPLOYED`, `MODIFIED`, or `SYNCED`.
    """
    service_path = existing_paths.get(service_name)
    timer_path = existing_paths.get(timer_name)
    if service_path is None and timer_path is None:
        return SyncState.NOT_DEPLOYED
    if service_path is None or timer_path is None:
        return SyncState.MODIFIED
    if _read_unit_text(service_path) != desired_units[service_name]:
        return SyncState.MODIFIED
    if _read_unit_text(timer_path) != desired_units[timer_name]:
        return SyncState.MODIFIED
    return SyncState.SYNCED
