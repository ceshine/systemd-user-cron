"""Rich terminal formatting for tables, diffs, and apply summaries."""

from datetime import UTC, datetime

from rich.text import Text
from rich.panel import Panel
from rich.table import Table
from rich.markup import escape
from rich.console import Console

from systemd_user_cron.models import CronConfig, TaskConfig, DEFAULT_PERSISTENT, DEFAULT_RANDOMIZED_DELAY_SEC
from systemd_user_cron.planner import SyncState, ChangePlan, FileAction, ApplyResult, StatusReport
from systemd_user_cron.systemd import UnitState


def format_relative_delta(delta_seconds: float) -> str:
    """Format a signed time offset in seconds as a compact human-readable string.

    Args:
        delta_seconds (float): Seconds relative to now (positive = future, negative = past).

    Returns:
        str: Compact relative text such as `in 2h 15m` or `3d 4h ago`.
    """
    future = delta_seconds >= 0
    total = int(abs(delta_seconds))
    if total < 60:
        span = f"{total}s"
    elif total < 3600:
        minutes, seconds = divmod(total, 60)
        span = f"{minutes}m" if seconds == 0 else f"{minutes}m {seconds}s"
    elif total < 86400:
        hours, rem = divmod(total, 3600)
        minutes = rem // 60
        span = f"{hours}h" if minutes == 0 else f"{hours}h {minutes}m"
    else:
        days, rem = divmod(total, 86400)
        hours = rem // 3600
        span = f"{days}d" if hours == 0 else f"{days}d {hours}h"
    return f"in {span}" if future else f"{span} ago"


def format_timestamp(value: datetime | None, *, now: datetime | None = None) -> str:
    """Format a UTC datetime in local time with a relative offset hint.

    Args:
        value (datetime | None): Aware datetime to format, or None.
        now (datetime | None): Reference UTC time for relative formatting (defaults to current UTC time).

    Returns:
        str: Formatted timestamp string, or `-` when unset.
    """
    if value is None:
        return "-"
    reference = datetime.now(tz=UTC) if now is None else now
    local_dt = value.astimezone()
    relative = format_relative_delta((value - reference).total_seconds())
    return f"{local_dt:%Y-%m-%d %H:%M} ({relative})"


def format_task_flags(task: TaskConfig) -> str:
    """Build a concise comma-separated summary of non-default task options.

    Args:
        task (TaskConfig): Task configuration model.

    Returns:
        str: Flag summary string, or `-` if all options use defaults.
    """
    flags: list[str] = []
    if task.use_shell:
        flags.append("shell")
    if task.requires_graphical_session:
        flags.append("gui")
    if task.working_directory is not None:
        flags.append("cwd")
    if task.environment:
        flags.append(f"env({len(task.environment)})")
    if task.effective_randomized_delay_sec != DEFAULT_RANDOMIZED_DELAY_SEC:
        flags.append(f"delay={task.effective_randomized_delay_sec}")
    if task.effective_persistent != DEFAULT_PERSISTENT:
        flags.append("no-persist")
    return ", ".join(flags) if flags else "-"


def format_sync_badge(sync_state: SyncState) -> Text:
    """Style a configuration-to-disk sync state for Rich tables.

    Args:
        sync_state (SyncState): Synchronization status enum value.

    Returns:
        Text: Styled Rich text badge.
    """
    if sync_state == SyncState.SYNCED:
        return Text("synced", style="green")
    if sync_state == SyncState.MODIFIED:
        return Text("drift", style="yellow")
    return Text("not deployed", style="red")


def format_timer_state(state: UnitState) -> Text:
    """Style a timer's live systemd enabled and active states.

    Args:
        state (UnitState): Live systemd unit state for a `.timer` unit.

    Returns:
        Text: Styled Rich text summary.
    """
    if state.load_state == "not-found":
        return Text("not found", style="dim")

    enabled_label = state.unit_file_state or "unknown"
    active_label = state.active_state
    label = f"{enabled_label} / {active_label}"

    if state.is_enabled and state.is_active:
        return Text(label, style="green")
    if state.active_state == "failed":
        return Text(label, style="red")
    return Text(label, style="yellow")


def format_service_result(state: UnitState | None) -> Text:
    """Style a service unit's last recorded execution result.

    Args:
        state (UnitState | None): Live systemd state for a `.service` unit, or None.

    Returns:
        Text: Styled Rich text summary.
    """
    if state is None or state.load_state == "not-found":
        return Text("-", style="dim")
    if state.active_state == "activating":
        return Text("running", style="cyan")
    if not state.result:
        return Text("-", style="dim")
    if state.result == "success":
        return Text("success", style="green")
    if state.exec_main_status is not None and state.exec_main_status != 0:
        return Text(f"{state.result} ({state.exec_main_status})", style="red")
    return Text(state.result, style="red")


def render_config_table(config: CronConfig, console: Console) -> None:
    """Render a Rich table listing all configured tasks from YAML.

    Args:
        config (CronConfig): Validated task configuration.
        console (Console): Rich console to write output to.
    """
    table = Table(title=f"Configured Tasks (prefix: {escape(config.task_prefix)})", show_lines=False)
    table.add_column("Task", style="bold cyan", no_wrap=True)
    table.add_column("Schedule / Triggers", style="magenta")
    table.add_column("Flags", style="yellow", no_wrap=True)
    table.add_column("Command", overflow="fold")

    for task in config.scheduled_tasks:
        table.add_row(
            Text(task.name),
            Text(task.schedule_summary()),
            Text(format_task_flags(task)),
            Text(task.command),
        )

    console.print(table)
    if not config.scheduled_tasks:
        console.print("[dim]No scheduled tasks defined in configuration.[/dim]")


def render_status_report(report: StatusReport, console: Console, *, now: datetime | None = None) -> None:
    """Render Rich tables comparing configured tasks against live systemd state.

    Args:
        report (StatusReport): Aggregated status report from `collect_status`.
        console (Console): Rich console to write output to.
        now (datetime | None): Optional UTC reference time for deterministic relative formatting.
    """
    table = Table(title=f"Managed Tasks (prefix: {escape(report.task_prefix)})", show_lines=False)
    table.add_column("Task", style="bold cyan", no_wrap=True)
    table.add_column("Config", no_wrap=True)
    table.add_column("Timer State", no_wrap=True)
    table.add_column("Next Run")
    table.add_column("Last Run")
    table.add_column("Last Result", no_wrap=True)
    table.add_column("Schedule", style="magenta")

    for row in report.tasks:
        table.add_row(
            Text(row.task.name),
            format_sync_badge(row.sync_state),
            format_timer_state(row.timer_state),
            Text(format_timestamp(row.next_trigger, now=now)),
            Text(format_timestamp(row.last_trigger, now=now)),
            format_service_result(row.service_state),
            Text(row.task.schedule_summary()),
        )

    console.print(table)
    if not report.tasks:
        console.print("[dim]No scheduled tasks defined in configuration.[/dim]")

    if report.orphans:
        orphan_table = Table(
            title=f"Orphaned Units ({escape(report.task_prefix)}*)",
            title_style="bold yellow",
            show_lines=False,
        )
        orphan_table.add_column("Unit File", style="yellow", no_wrap=True)
        orphan_table.add_column("Load", no_wrap=True)
        orphan_table.add_column("Active", no_wrap=True)
        orphan_table.add_column("Enabled", no_wrap=True)

        for orphan in report.orphans:
            orphan_table.add_row(
                Text(orphan.filename),
                Text(orphan.state.load_state),
                Text(orphan.state.active_state),
                Text(orphan.state.unit_file_state or "-"),
            )

        console.print()
        console.print(orphan_table)
        console.print("[yellow]Tip:[/yellow] Run `ucron diff` or `ucron apply` to remove orphaned units.")

    if report.unmanaged_timers:
        unmanaged_table = Table(title="Other User Timers (unmanaged)", show_lines=False)
        unmanaged_table.add_column("Timer", style="bold", no_wrap=True)
        unmanaged_table.add_column("Activates", style="dim", no_wrap=True)
        unmanaged_table.add_column("Timer State", no_wrap=True)
        unmanaged_table.add_column("Next Run")
        unmanaged_table.add_column("Last Run")
        unmanaged_table.add_column("Last Result", no_wrap=True)

        for row in report.unmanaged_timers:
            unmanaged_table.add_row(
                Text(row.entry.unit),
                Text(row.entry.activates or "-"),
                format_timer_state(row.timer_state),
                Text(format_timestamp(row.entry.next_trigger, now=now)),
                Text(format_timestamp(row.entry.last_trigger, now=now)),
                format_service_result(row.service_state),
            )

        console.print()
        console.print(unmanaged_table)


def _format_unified_diff_text(diff_text: str) -> Text:
    """Colorize unified diff lines for Rich display.

    Args:
        diff_text (str): Plain unified diff output.

    Returns:
        Text: Styled Rich text representation.
    """
    styled = Text()
    for line in diff_text.splitlines(keepends=True):
        if line.startswith(("+++", "---")):
            styled.append(line, style="bold")
        elif line.startswith("@@"):
            styled.append(line, style="cyan")
        elif line.startswith("+"):
            styled.append(line, style="green")
        elif line.startswith("-"):
            styled.append(line, style="red")
        else:
            styled.append(line)
    return styled


def render_change_plan(plan: ChangePlan, console: Console, *, show_diffs: bool = True) -> None:
    """Render a summary and optional unified diffs for a `ChangePlan`.

    Args:
        plan (ChangePlan): Computed reconciliation plan.
        console (Console): Rich console to write output to.
        show_diffs (bool): When True, display colorized unified diffs for each mutated unit file.
    """
    if not plan.has_changes:
        console.print("[green]No changes needed. Everything is in sync.[/green]")
        return

    action_styles = {
        FileAction.CREATE: ("+ create", "green"),
        FileAction.UPDATE: ("~ update", "yellow"),
        FileAction.DELETE: ("- delete", "red"),
    }

    if plan.mutated_files:
        table = Table(title=f"Unit File Changes ({escape(str(plan.unit_dir))})", show_lines=False)
        table.add_column("Action", no_wrap=True)
        table.add_column("Unit File", style="bold")
        for change in plan.mutated_files:
            label, style = action_styles[change.action]
            table.add_row(Text(label, style=style), Text(change.filename))
        console.print(table)

        if show_diffs:
            for change in plan.mutated_files:
                if not change.diff:
                    continue
                label, style = action_styles[change.action]
                console.print(
                    Panel(
                        _format_unified_diff_text(change.diff.rstrip("\n")),
                        title=f"[{style}]{label}[/{style}] {escape(change.filename)}",
                        border_style=style,
                        expand=False,
                    )
                )

    systemd_actions: list[str] = []
    for timer_name in plan.orphan_timers_to_disable:
        systemd_actions.append(f"[red]disable --now[/red] {escape(timer_name)}")
    if plan.needs_daemon_reload:
        systemd_actions.append("[cyan]daemon-reload[/cyan]")
    for timer_name in plan.timers_to_enable_start:
        systemd_actions.append(f"[green]enable --now[/green] {escape(timer_name)}")
    for timer_name in plan.timers_to_restart:
        systemd_actions.append(f"[yellow]restart[/yellow] {escape(timer_name)}")

    if systemd_actions:
        console.print("[bold]Planned systemd actions:[/bold]")
        for item in systemd_actions:
            console.print(f"  - {item}")


def render_apply_result(result: ApplyResult, console: Console) -> None:
    """Render a concise summary after executing or dry-running `apply_plan`.

    Args:
        result (ApplyResult): Outcome from `apply_plan`.
        console (Console): Rich console to write output to.
    """
    plan = result.plan
    if not plan.has_changes:
        console.print("[green]No changes applied. Everything is already in sync.[/green]")
        return

    if not result.applied:
        console.print("[yellow]Dry run (--check): no files or systemd units were modified.[/yellow]")
        return

    created = sum(1 for c in plan.file_changes if c.action == FileAction.CREATE)
    updated = sum(1 for c in plan.file_changes if c.action == FileAction.UPDATE)
    deleted = sum(1 for c in plan.file_changes if c.action == FileAction.DELETE)
    enabled = len(plan.timers_to_enable_start)
    restarted = len(plan.timers_to_restart)
    disabled = len(plan.orphan_timers_to_disable)

    parts = [f"{created} created", f"{updated} updated", f"{deleted} deleted"]
    if result.reloaded:
        parts.append("daemon reloaded")
    if enabled:
        parts.append(f"{enabled} enabled/started")
    if restarted:
        parts.append(f"{restarted} restarted")
    if disabled:
        parts.append(f"{disabled} orphan(s) stopped/disabled")

    console.print(f"[green]Applied changes:[/green] {', '.join(parts)}.")
