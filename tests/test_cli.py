"""CLI tests for all `ucron` Typer subcommands."""

import logging
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.conftest import FakeSystemdClient
from systemd_user_cron import cli
from systemd_user_cron.cli import APP

RUNNER = CliRunner()


def test_cli_validate_and_list(sample_config_file: Path) -> None:
    """`validate` and `list` succeed without touching systemd."""
    val_result = RUNNER.invoke(APP, ["validate", "-c", str(sample_config_file)])
    assert val_result.exit_code == 0
    assert "Configuration valid" in val_result.output
    assert "2 task(s)" in val_result.output

    list_result = RUNNER.invoke(APP, ["list", "-c", str(sample_config_file)])
    assert list_result.exit_code == 0
    assert "daily-report" in list_result.output
    assert "sync-docs" in list_result.output


def test_cli_validate_invalid_config_exits_nonzero(tmp_path: Path) -> None:
    """Invalid configuration produces exit code 1 and descriptive error."""
    bad = tmp_path / "bad.yml"
    bad.write_text("task_prefix: ''\nscheduled_tasks: []\n", encoding="utf-8")
    result = RUNNER.invoke(APP, ["validate", "-c", str(bad)])
    assert result.exit_code == 1
    assert "Error:" in result.output


def test_cli_diff_apply_and_status(
    sample_config_file: Path,
    unit_dir: Path,
    fake_systemd: FakeSystemdClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`diff`, `apply --check`, `apply`, and `status` work end-to-end against fake systemd."""
    monkeypatch.setattr(cli, "get_systemd_client", lambda: fake_systemd)

    diff_res = RUNNER.invoke(APP, ["diff", "-c", str(sample_config_file), "--unit-dir", str(unit_dir)])
    assert diff_res.exit_code == 0
    assert "test-daily-report.service" in diff_res.output
    assert list(unit_dir.iterdir()) == []

    check_res = RUNNER.invoke(APP, ["apply", "--check", "-c", str(sample_config_file), "--unit-dir", str(unit_dir)])
    assert check_res.exit_code == 0
    assert "Dry run (--check)" in check_res.output
    assert list(unit_dir.iterdir()) == []

    apply_res = RUNNER.invoke(APP, ["apply", "-c", str(sample_config_file), "--unit-dir", str(unit_dir)])
    assert apply_res.exit_code == 0
    assert "4 created" in apply_res.output
    assert (unit_dir / "test-daily-report.timer").exists()

    status_res = RUNNER.invoke(APP, ["status", "-c", str(sample_config_file), "--unit-dir", str(unit_dir)])
    assert status_res.exit_code == 0
    assert "daily-report" in status_res.output
    assert "synced" in status_res.output


def test_cli_logs_and_run_shortcuts(
    sample_config_file: Path,
    fake_systemd: FakeSystemdClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`logs` and `run` resolve task names (short or full) and dispatch to `SystemdClient`."""
    monkeypatch.setattr(cli, "get_systemd_client", lambda: fake_systemd)

    logs_res = RUNNER.invoke(APP, ["logs", "daily-report", "-c", str(sample_config_file), "-n", "25", "-f"])
    assert logs_res.exit_code == 0
    assert ("logs", "test-daily-report.service", "25", "follow") in fake_systemd.calls

    run_res = RUNNER.invoke(APP, ["run", "sync-docs", "-c", str(sample_config_file), "--no-block"])
    assert run_res.exit_code == 0
    assert ("start", "test-sync-docs.service", "no-block") in fake_systemd.calls
    assert "Triggered test-sync-docs.service" in run_res.output

    missing_res = RUNNER.invoke(APP, ["run", "does-not-exist", "-c", str(sample_config_file)])
    assert missing_res.exit_code == 1
    assert "Unknown task" in missing_res.output


def test_cli_escapes_markup_in_commands_and_errors(tmp_path: Path) -> None:
    """Bracketed Rich-like tokens in commands or task arguments never trigger `MarkupError`."""
    cfg_path = tmp_path / "brackets.yml"
    cfg_path.write_text(
        """\
task_prefix: "test-"
scheduled_tasks:
  - name: grep-task
    command: "/usr/bin/grep '[/red][bold]' /tmp/data.txt"
    schedule: daily
""",
        encoding="utf-8",
    )

    list_res = RUNNER.invoke(APP, ["list", "-c", str(cfg_path)])
    assert list_res.exit_code == 0
    assert "[/red][bold]" in list_res.output

    bad_task_res = RUNNER.invoke(APP, ["run", "[/red]bad", "-c", str(cfg_path)])
    assert bad_task_res.exit_code == 1
    assert "Unknown task '[/red]bad'" in bad_task_res.output


def test_cli_handles_filesystem_oserror_and_logs_ctrl_c(
    sample_config_file: Path,
    unit_dir: Path,
    fake_systemd: FakeSystemdClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Filesystem `OSError` exits with code 1; `KeyboardInterrupt` during `logs` exits with code 0."""
    monkeypatch.setattr(cli, "get_systemd_client", lambda: fake_systemd)

    def _raise_oserror(*_args: object, **_kwargs: object) -> object:
        msg = "Permission denied [/red]"
        raise PermissionError(msg)

    monkeypatch.setattr(cli, "collect_status", _raise_oserror)
    status_res = RUNNER.invoke(APP, ["status", "-c", str(sample_config_file), "--unit-dir", str(unit_dir)])
    assert status_res.exit_code == 1
    assert "Filesystem error:" in status_res.output
    assert "Permission denied [/red]" in status_res.output

    def _raise_interrupt(*_args: object, **_kwargs: object) -> int:
        raise KeyboardInterrupt

    monkeypatch.setattr(fake_systemd, "stream_logs", _raise_interrupt)
    logs_res = RUNNER.invoke(APP, ["logs", "daily-report", "-c", str(sample_config_file), "-f"])
    assert logs_res.exit_code == 0


def test_cli_logs_info_when_using_default_config_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Running a command without `-c` or `$UCRON_CONFIG` emits an INFO message to stderr about the default path."""
    default_cfg = tmp_path / "task_configs" / "default.yml"
    default_cfg.parent.mkdir(parents=True)
    default_cfg.write_text(
        """\
task_prefix: "test-"
scheduled_tasks:
  - name: hello
    command: /usr/bin/true
    schedule: daily
""",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("UCRON_CONFIG", raising=False)

    package_logger = logging.getLogger("systemd_user_cron")
    original_level = package_logger.level
    original_handlers = list(package_logger.handlers)
    package_logger.setLevel(logging.NOTSET)
    package_logger.handlers.clear()
    try:
        caplog.clear()
        default_res = RUNNER.invoke(APP, ["validate"])
        assert default_res.exit_code == 0
        assert "INFO" in default_res.stderr
        assert "default config path" in default_res.stderr
        assert "default config path" not in default_res.stdout
        config_records = [r for r in caplog.records if r.name == "systemd_user_cron.config"]
        assert len(config_records) == 1
        assert config_records[0].levelno == logging.INFO
        assert str(default_cfg) in config_records[0].getMessage()

        caplog.clear()
        explicit_res = RUNNER.invoke(APP, ["validate", "-c", str(default_cfg)])
        assert explicit_res.exit_code == 0
        assert [r for r in caplog.records if r.name == "systemd_user_cron.config"] == []
        assert "default config path" not in explicit_res.stderr
        assert "default config path" not in explicit_res.stdout
    finally:
        package_logger.setLevel(original_level)
        package_logger.handlers[:] = original_handlers
