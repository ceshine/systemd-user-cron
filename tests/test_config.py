"""Unit tests for config path resolution and multi-file YAML layering."""

import logging
from pathlib import Path

import pytest

from systemd_user_cron.config import ConfigError, load_config, CONFIG_ENV_VAR, resolve_config_paths


def test_resolve_config_paths_precedence(tmp_path: Path) -> None:
    """CLI flags take precedence over $UCRON_CONFIG, which takes precedence over ./task_configs/default.yml."""
    explicit = [tmp_path / "a.yml", tmp_path / "b.yml"]
    assert resolve_config_paths(explicit, env={CONFIG_ENV_VAR: "/ignored.yml"}, cwd=tmp_path) == explicit

    env_resolved = resolve_config_paths(
        None,
        env={CONFIG_ENV_VAR: f"{tmp_path / 'one.yml'} : {tmp_path / 'two.yml'} "},
        cwd=tmp_path,
    )
    assert env_resolved == [tmp_path / "one.yml", tmp_path / "two.yml"]

    default_resolved = resolve_config_paths(None, env={}, cwd=tmp_path)
    assert default_resolved == [tmp_path / "task_configs" / "default.yml"]


def test_resolve_config_paths_logs_info_only_for_default_path(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An INFO log is emitted only when falling back to the default config path."""
    with caplog.at_level(logging.INFO, logger="systemd_user_cron.config"):
        resolve_config_paths([tmp_path / "explicit.yml"], env={}, cwd=tmp_path)
        resolve_config_paths(None, env={CONFIG_ENV_VAR: str(tmp_path / "env.yml")}, cwd=tmp_path)
    assert caplog.records == []

    expected_default = tmp_path / "task_configs" / "default.yml"
    with caplog.at_level(logging.INFO, logger="systemd_user_cron.config"):
        resolved = resolve_config_paths(None, env={}, cwd=tmp_path)
    assert resolved == [expected_default]
    assert len(caplog.records) == 1
    assert caplog.records[0].levelno == logging.INFO
    assert str(expected_default) in caplog.records[0].getMessage()

    caplog.clear()
    with caplog.at_level(logging.INFO, logger="systemd_user_cron.config"):
        resolved_blank_env = resolve_config_paths(None, env={CONFIG_ENV_VAR: " : "}, cwd=tmp_path)
    assert resolved_blank_env == [expected_default]
    assert len(caplog.records) == 1
    assert caplog.records[0].levelno == logging.INFO


def test_load_config_layering_and_prefix_override(tmp_path: Path) -> None:
    """Later config files override overlapping top-level keys, and `--task-prefix` overrides both."""
    base = tmp_path / "base.yml"
    base.write_text(
        """\
task_prefix: "base-"
scheduled_tasks:
  - name: task-a
    command: /usr/bin/true
    schedule: daily
""",
        encoding="utf-8",
    )
    overlay = tmp_path / "overlay.yml"
    overlay.write_text(
        """\
task_prefix: "work-"
""",
        encoding="utf-8",
    )

    layered = load_config([base, overlay])
    assert layered.task_prefix == "work-"
    assert [t.name for t in layered.scheduled_tasks] == ["task-a"]

    overridden = load_config([base, overlay], task_prefix_override="dev-")
    assert overridden.task_prefix == "dev-"


def test_load_config_errors(tmp_path: Path) -> None:
    """Missing files, invalid YAML syntax, and non-mapping roots raise `ConfigError`."""
    with pytest.raises(ConfigError, match="not found"):
        load_config([tmp_path / "missing.yml"])

    bad_yaml = tmp_path / "bad.yml"
    bad_yaml.write_text("task_prefix: [unclosed", encoding="utf-8")
    with pytest.raises(ConfigError, match="Invalid YAML syntax"):
        load_config([bad_yaml])

    non_mapping = tmp_path / "list.yml"
    non_mapping.write_text("- item1\n- item2\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="YAML mapping"):
        load_config([non_mapping])

    non_utf8 = tmp_path / "binary.yml"
    non_utf8.write_bytes(b"\xff\xfe\x00\x80")
    with pytest.raises(ConfigError, match="Failed to read configuration file"):
        load_config([non_utf8])


def test_load_bundled_example_config() -> None:
    """The repository's `task_configs/tasks.yml.example` loads and validates cleanly."""
    repo_root = Path(__file__).resolve().parents[1]
    example = load_config([repo_root / "task_configs" / "tasks.yml.example"])
    assert example.task_prefix == "example-"
    assert len(example.scheduled_tasks) == 6
