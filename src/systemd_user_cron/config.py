"""YAML configuration discovery, layering, and loading."""

import os
import logging
from pathlib import Path
from typing import Any
from collections.abc import Mapping, Sequence

import yaml
from pydantic import ValidationError

from systemd_user_cron.models import CronConfig

LOGGER = logging.getLogger(__name__)
CONFIG_ENV_VAR = "UCRON_CONFIG"
DEFAULT_CONFIG_PATH = Path("task_configs") / "default.yml"


class ConfigError(Exception):
    """Raised when configuration files cannot be found, parsed, or validated."""


def resolve_config_paths(
    explicit_paths: Sequence[Path] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
) -> list[Path]:
    """Resolve configuration file paths from CLI options, environment, or default `./task_configs/default.yml`.

    Precedence order:
    1. Explicit CLI `-c/--config` paths (if provided).
    2. Colon-separated paths in `$UCRON_CONFIG` (if set and non-empty).
    3. `task_configs/default.yml` in the current working directory.

    Args:
        explicit_paths (Sequence[Path] | None): Paths passed via CLI flags.
        env (Mapping[str, str] | None): Optional environment mapping override (defaults to `os.environ`).
        cwd (Path | None): Optional working directory override (defaults to `Path.cwd()`).

    Returns:
        list[Path]: Ordered list of configuration paths to load and layer.
    """
    if explicit_paths:
        return [path.expanduser() for path in explicit_paths]

    effective_env = os.environ if env is None else env
    raw_env_value = effective_env.get(CONFIG_ENV_VAR, "").strip()
    if raw_env_value:
        env_paths = [
            Path(segment.strip()).expanduser() for segment in raw_env_value.split(os.pathsep) if segment.strip()
        ]
        if env_paths:
            return env_paths

    base_dir = Path.cwd() if cwd is None else cwd
    default_path = base_dir / DEFAULT_CONFIG_PATH
    LOGGER.info("No config path provided; using default config path: %s", default_path)
    return [default_path]


def load_config(
    paths: Sequence[Path],
    *,
    task_prefix_override: str | None = None,
) -> CronConfig:
    """Load, layer, and validate one or more YAML configuration files.

    When multiple files are provided, top-level keys from later files override earlier ones
    (matching Ansible `-e @file1.yml -e @file2.yml` semantics).

    Args:
        paths (Sequence[Path]): Ordered configuration file paths to load.
        task_prefix_override (str | None): Optional CLI override for `task_prefix`.

    Returns:
        CronConfig: Validated configuration model.

    Raises:
        ConfigError: If no paths are provided, any file is missing/unreadable/invalid YAML,
            or Pydantic validation fails.
    """
    if not paths:
        msg = "No configuration files specified."
        raise ConfigError(msg)

    merged: dict[str, Any] = {}
    for path in paths:
        if not path.exists():
            msg = f"Configuration file not found: {path}"
            raise ConfigError(msg)
        if not path.is_file():
            msg = f"Configuration path is not a file: {path}"
            raise ConfigError(msg)

        try:
            raw_text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            msg = f"Failed to read configuration file '{path}': {exc}"
            raise ConfigError(msg) from exc

        try:
            parsed: Any = yaml.safe_load(raw_text)
        except yaml.YAMLError as exc:
            msg = f"Invalid YAML syntax in '{path}': {exc}"
            raise ConfigError(msg) from exc

        if parsed is None:
            continue
        if not isinstance(parsed, dict):
            msg = f"Configuration file '{path}' must contain a YAML mapping at top level."
            raise ConfigError(msg)

        merged.update(parsed)

    if task_prefix_override is not None:
        merged["task_prefix"] = task_prefix_override

    try:
        return CronConfig.model_validate(merged)
    except ValidationError as exc:
        formatted_errors = _format_validation_error(exc)
        source_desc = ", ".join(str(p) for p in paths)
        msg = f"Configuration validation failed ({source_desc}):\n{formatted_errors}"
        raise ConfigError(msg) from exc


def _format_validation_error(error: ValidationError) -> str:
    """Format Pydantic validation errors into concise, readable bullet points.

    Args:
        error (ValidationError): Pydantic validation exception.

    Returns:
        str: Multi-line human-readable error summary.
    """
    lines: list[str] = []
    for detail in error.errors():
        loc = ".".join(str(part) for part in detail["loc"]) or "<root>"
        lines.append(f"  - {loc}: {detail['msg']}")
    return "\n".join(lines)
