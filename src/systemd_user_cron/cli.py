"""Typer CLI entrypoint (`ucron`) for systemd-user-cron."""

import logging
from pathlib import Path
from typing import Annotated

import typer
from rich.markup import escape
from rich.console import Console
from rich.logging import RichHandler

from systemd_user_cron.config import ConfigError, load_config, resolve_config_paths
from systemd_user_cron.models import CronConfig, TaskConfig
from systemd_user_cron.planner import apply_plan, plan_changes, collect_status, default_systemd_user_dir
from systemd_user_cron.systemd import SystemdError, SystemdClient, SubprocessSystemdClient
from systemd_user_cron.rendering import (
    render_change_plan,
    render_apply_result,
    render_config_table,
    render_status_report,
)

LOGGER = logging.getLogger(__name__)
APP = typer.Typer(
    name="ucron",
    help="Declarative YAML-driven CLI for managing user-level systemd timers and services.",
    no_args_is_help=True,
)
CONSOLE = Console()
ERR_CONSOLE = Console(stderr=True)

ConfigOption = Annotated[
    list[Path] | None,
    typer.Option(
        "-c",
        "--config",
        help=(
            "YAML config file(s); repeatable (later files override earlier ones). "
            "Defaults to $UCRON_CONFIG or ./task_configs/default.yml."
        ),
    ),
]
PrefixOption = Annotated[
    str | None,
    typer.Option(
        "--task-prefix",
        help="Override task_prefix defined in YAML configuration.",
    ),
]
UnitDirOption = Annotated[
    Path | None,
    typer.Option(
        "--unit-dir",
        help="Override target systemd user unit directory (default: ~/.config/systemd/user).",
    ),
]


def _configure_logging() -> None:
    """Configure package logging to emit INFO and higher messages to stderr."""
    package_logger = logging.getLogger("systemd_user_cron")
    if package_logger.level == logging.NOTSET:
        package_logger.setLevel(logging.INFO)
    if all(isinstance(existing, logging.NullHandler) for existing in package_logger.handlers):
        handler = RichHandler(
            console=ERR_CONSOLE,
            show_time=False,
            show_path=False,
            markup=False,
        )
        handler.setFormatter(logging.Formatter("%(message)s"))
        package_logger.addHandler(handler)


@APP.callback()
def main() -> None:
    """Configure CLI logging before executing a subcommand."""
    _configure_logging()


def get_systemd_client() -> SystemdClient:
    """Create the default systemd client instance.

    Returns:
        SystemdClient: Subprocess-backed systemd client.
    """
    return SubprocessSystemdClient()


def _load_validated_config(config_paths: list[Path] | None, task_prefix: str | None) -> tuple[CronConfig, list[Path]]:
    """Resolve and load configuration files, exiting cleanly on `ConfigError`.

    Args:
        config_paths (list[Path] | None): Explicit CLI config paths, if provided.
        task_prefix (str | None): Optional `task_prefix` override.

    Returns:
        tuple[CronConfig, list[Path]]: Loaded configuration model and resolved file paths.

    Raises:
        typer.Exit: With exit code 1 if configuration loading or validation fails.
    """
    resolved = resolve_config_paths(config_paths)
    try:
        config = load_config(resolved, task_prefix_override=task_prefix)
    except ConfigError as exc:
        ERR_CONSOLE.print(f"[bold red]Error:[/bold red] {escape(str(exc))}")
        raise typer.Exit(code=1) from exc
    return config, resolved


def _resolve_task_or_exit(config: CronConfig, task_name: str) -> TaskConfig:
    """Look up a task by name or exit with a helpful error message listing available tasks.

    Args:
        config (CronConfig): Loaded configuration.
        task_name (str): Short task name or full unit name provided by the user.

    Returns:
        TaskConfig: Matched task configuration.

    Raises:
        typer.Exit: With exit code 1 if no task matches `task_name`.
    """
    task = config.get_task(task_name)
    if task is None:
        available = ", ".join(t.name for t in config.scheduled_tasks) or "(none)"
        ERR_CONSOLE.print(
            f"[bold red]Error:[/bold red] Unknown task '{escape(task_name)}'. Available tasks: {escape(available)}"
        )
        raise typer.Exit(code=1)
    return task


def _resolve_unit_dir(unit_dir: Path | None) -> Path:
    """Resolve the target systemd unit directory.

    Args:
        unit_dir (Path | None): Optional CLI override path.

    Returns:
        Path: Expanded target unit directory path.
    """
    return default_systemd_user_dir() if unit_dir is None else unit_dir.expanduser()


@APP.command()
def validate(
    config: ConfigOption = None,
    task_prefix: PrefixOption = None,
) -> None:
    """Validate YAML configuration without modifying disk or systemd.

    Args:
        config (ConfigOption): Optional YAML configuration path(s).
        task_prefix (PrefixOption): Optional `task_prefix` override.
    """
    loaded, resolved = _load_validated_config(config, task_prefix)
    sources = ", ".join(str(path) for path in resolved)
    CONSOLE.print(
        f"[green]Configuration valid[/green]: {len(loaded.scheduled_tasks)} task(s), "
        f"prefix='{escape(loaded.task_prefix)}' ({escape(sources)})."
    )


@APP.command("list")
def list_tasks(
    config: ConfigOption = None,
    task_prefix: PrefixOption = None,
) -> None:
    """Display a Rich table of configured tasks from YAML.

    Args:
        config (ConfigOption): Optional YAML configuration path(s).
        task_prefix (PrefixOption): Optional `task_prefix` override.
    """
    loaded, _ = _load_validated_config(config, task_prefix)
    render_config_table(loaded, CONSOLE)


@APP.command()
def status(
    config: ConfigOption = None,
    task_prefix: PrefixOption = None,
    unit_dir: UnitDirOption = None,
    all_timers: Annotated[
        bool,
        typer.Option("-a", "--all", help="Also display non-managed live user timers."),
    ] = False,
) -> None:
    """Compare configured tasks against disk unit files and live systemd state.

    Args:
        config (ConfigOption): Optional YAML configuration path(s).
        task_prefix (PrefixOption): Optional `task_prefix` override.
        unit_dir (UnitDirOption): Optional unit directory override.
        all_timers (bool): Whether to include unmanaged user timers.
    """
    loaded, _ = _load_validated_config(config, task_prefix)
    target_dir = _resolve_unit_dir(unit_dir)
    client = get_systemd_client()
    try:
        report = collect_status(loaded, target_dir, client, include_unmanaged=all_timers)
    except SystemdError as exc:
        ERR_CONSOLE.print(f"[bold red]Systemd error:[/bold red] {escape(str(exc))}")
        raise typer.Exit(code=1) from exc
    except OSError as exc:
        ERR_CONSOLE.print(f"[bold red]Filesystem error:[/bold red] {escape(str(exc))}")
        raise typer.Exit(code=1) from exc
    render_status_report(report, CONSOLE)


@APP.command()
def diff(
    config: ConfigOption = None,
    task_prefix: PrefixOption = None,
    unit_dir: UnitDirOption = None,
) -> None:
    """Show unified diffs and planned systemd changes with zero side effects.

    Args:
        config (ConfigOption): Optional YAML configuration path(s).
        task_prefix (PrefixOption): Optional `task_prefix` override.
        unit_dir (UnitDirOption): Optional unit directory override.
    """
    loaded, _ = _load_validated_config(config, task_prefix)
    target_dir = _resolve_unit_dir(unit_dir)
    client = get_systemd_client()
    try:
        plan = plan_changes(loaded, target_dir, client)
    except SystemdError as exc:
        ERR_CONSOLE.print(f"[bold red]Systemd error:[/bold red] {escape(str(exc))}")
        raise typer.Exit(code=1) from exc
    except OSError as exc:
        ERR_CONSOLE.print(f"[bold red]Filesystem error:[/bold red] {escape(str(exc))}")
        raise typer.Exit(code=1) from exc
    render_change_plan(plan, CONSOLE, show_diffs=True)


@APP.command()
def apply(
    config: ConfigOption = None,
    task_prefix: PrefixOption = None,
    unit_dir: UnitDirOption = None,
    check: Annotated[
        bool,
        typer.Option("-n", "--check", help="Dry run: show planned changes without modifying disk or systemd."),
    ] = False,
    show_diff: Annotated[
        bool,
        typer.Option("--diff", help="Show unified unit file diffs before applying."),
    ] = False,
) -> None:
    """Render unit files, remove orphans, reload systemd if needed, and enable timers.

    Args:
        config (ConfigOption): Optional YAML configuration path(s).
        task_prefix (PrefixOption): Optional `task_prefix` override.
        unit_dir (UnitDirOption): Optional unit directory override.
        check (bool): When True, perform a dry run with zero side effects.
        show_diff (bool): When True, display unified unit diffs alongside the summary.
    """
    loaded, _ = _load_validated_config(config, task_prefix)
    target_dir = _resolve_unit_dir(unit_dir)
    client = get_systemd_client()
    try:
        plan = plan_changes(loaded, target_dir, client)
        if plan.has_changes:
            render_change_plan(plan, CONSOLE, show_diffs=check or show_diff)
        result = apply_plan(plan, client, check=check)
    except SystemdError as exc:
        ERR_CONSOLE.print(f"[bold red]Systemd error:[/bold red] {escape(str(exc))}")
        raise typer.Exit(code=1) from exc
    except OSError as exc:
        ERR_CONSOLE.print(f"[bold red]Filesystem error:[/bold red] {escape(str(exc))}")
        raise typer.Exit(code=1) from exc
    render_apply_result(result, CONSOLE)


@APP.command()
def logs(
    task: Annotated[str, typer.Argument(help="Task name (or full unit name) to inspect logs for.")],
    config: ConfigOption = None,
    task_prefix: PrefixOption = None,
    lines: Annotated[
        int,
        typer.Option("-n", "--lines", min=1, help="Number of recent journal lines to show."),
    ] = 50,
    follow: Annotated[
        bool,
        typer.Option("-f", "--follow", help="Follow new log entries."),
    ] = False,
) -> None:
    """Show `journalctl --user` logs for a configured task's service unit.

    Args:
        task (str): Task name or full unit name.
        config (ConfigOption): Optional YAML configuration path(s).
        task_prefix (PrefixOption): Optional `task_prefix` override.
        lines (int): Number of recent log lines to display.
        follow (bool): Whether to stream new log lines.
    """
    loaded, _ = _load_validated_config(config, task_prefix)
    matched = _resolve_task_or_exit(loaded, task)
    service_unit = matched.service_unit(loaded.task_prefix)
    client = get_systemd_client()
    try:
        exit_code = client.stream_logs(service_unit, lines=lines, follow=follow)
    except KeyboardInterrupt:
        return
    except SystemdError as exc:
        ERR_CONSOLE.print(f"[bold red]Systemd error:[/bold red] {escape(str(exc))}")
        raise typer.Exit(code=1) from exc
    if exit_code != 0:
        raise typer.Exit(code=exit_code)


@APP.command()
def run(
    task: Annotated[str, typer.Argument(help="Task name (or full unit name) to trigger immediately.")],
    config: ConfigOption = None,
    task_prefix: PrefixOption = None,
    no_block: Annotated[
        bool,
        typer.Option("--no-block", help="Return immediately without waiting for the oneshot service to finish."),
    ] = False,
) -> None:
    """Manually trigger a configured task's `.service` unit via `systemctl --user start`.

    Args:
        task (str): Task name or full unit name.
        config (ConfigOption): Optional YAML configuration path(s).
        task_prefix (PrefixOption): Optional `task_prefix` override.
        no_block (bool): Whether to pass `--no-block` to `systemctl start`.
    """
    loaded, _ = _load_validated_config(config, task_prefix)
    matched = _resolve_task_or_exit(loaded, task)
    service_unit = matched.service_unit(loaded.task_prefix)
    client = get_systemd_client()
    try:
        client.start_unit(service_unit, no_block=no_block)
    except SystemdError as exc:
        ERR_CONSOLE.print(f"[bold red]Systemd error:[/bold red] {escape(str(exc))}")
        raise typer.Exit(code=1) from exc
    mode_msg = "queued (--no-block)" if no_block else "completed"
    CONSOLE.print(f"[green]Triggered {escape(service_unit)}[/green] ({mode_msg}).")
