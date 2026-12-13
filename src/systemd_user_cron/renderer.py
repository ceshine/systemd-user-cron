"""Jinja2 unit file rendering for systemd `.service` and `.timer` files."""

import json
import shlex
from dataclasses import dataclass

from jinja2 import Environment, PackageLoader, StrictUndefined

from systemd_user_cron.models import CronConfig, TaskConfig


@dataclass(frozen=True)
class RenderedUnit:
    """A rendered systemd unit file ready for diffing or writing.

    Attributes:
        filename (str): Unit filename (e.g. `example-daily-report.service`).
        content (str): Rendered unit file contents ending with a newline.
    """

    filename: str
    content: str


class UnitRenderer:
    """Render `.service` and `.timer` unit files from Jinja2 templates."""

    def __init__(self, environment: Environment | None = None) -> None:
        """Initialize the unit renderer with a Jinja2 environment.

        Args:
            environment (Environment | None): Optional pre-configured Jinja2 environment.
                If omitted, a default environment loading bundled package templates is created.
        """
        self._env = create_jinja_environment() if environment is None else environment

    def render_service(self, task: TaskConfig, task_prefix: str) -> RenderedUnit:
        """Render the `.service` unit file for a single task.

        Args:
            task (TaskConfig): Validated task configuration.
            task_prefix (str): Unit prefix from top-level configuration.

        Returns:
            RenderedUnit: Rendered service unit filename and text content.
        """
        template = self._env.get_template("service.j2")
        content = template.render(task=task)
        return RenderedUnit(filename=task.service_unit(task_prefix), content=content)

    def render_timer(self, task: TaskConfig, task_prefix: str) -> RenderedUnit:
        """Render the `.timer` unit file for a single task.

        Args:
            task (TaskConfig): Validated task configuration.
            task_prefix (str): Unit prefix from top-level configuration.

        Returns:
            RenderedUnit: Rendered timer unit filename and text content.
        """
        template = self._env.get_template("timer.j2")
        content = template.render(task=task)
        return RenderedUnit(filename=task.timer_unit(task_prefix), content=content)

    def render_all(self, config: CronConfig) -> dict[str, str]:
        """Render all `.service` and `.timer` unit files for a configuration.

        Args:
            config (CronConfig): Validated top-level configuration.

        Returns:
            dict[str, str]: Mapping from unit filename to rendered unit file content.
        """
        rendered: dict[str, str] = {}
        for task in config.scheduled_tasks:
            service = self.render_service(task, config.task_prefix)
            timer = self.render_timer(task, config.task_prefix)
            rendered[service.filename] = service.content
            rendered[timer.filename] = timer.content
        return rendered


def create_jinja_environment() -> Environment:
    """Create the standard Jinja2 environment with systemd-safe quoting filters.

    Returns:
        Environment: Configured Jinja2 environment loading bundled unit templates.
    """
    env = Environment(
        loader=PackageLoader("systemd_user_cron", "templates"),
        autoescape=False,
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
        undefined=StrictUndefined,
    )
    env.filters["to_json"] = json.dumps
    env.filters["shell_quote"] = shlex.quote
    return env
