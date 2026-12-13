"""Unit tests for Jinja2 `.service` and `.timer` unit rendering."""

from systemd_user_cron.models import CronConfig, TaskConfig, TimerConfig
from systemd_user_cron.renderer import UnitRenderer


def test_render_simple_service_and_timer() -> None:
    """Basic schedule task renders clean `.service` and `.timer` units with defaults."""
    renderer = UnitRenderer()
    task = TaskConfig(
        name="daily-report",
        command="/usr/local/bin/generate_report --out /tmp/out.txt",
        schedule="daily",
    )

    service = renderer.render_service(task, "my-")
    assert service.filename == "my-daily-report.service"
    assert service.content == (
        "[Unit]\n"
        "Description=daily-report\n"
        "Wants=network-online.target\n"
        "After=network-online.target\n"
        "\n"
        "[Service]\n"
        "Type=oneshot\n"
        "ExecStart=/usr/local/bin/generate_report --out /tmp/out.txt\n"
        "\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )

    timer = renderer.render_timer(task, "my-")
    assert timer.filename == "my-daily-report.timer"
    assert timer.content == (
        "[Unit]\n"
        "Description=daily-report timer\n"
        "\n"
        "[Timer]\n"
        "OnCalendar=daily\n"
        "RandomizedDelaySec=30\n"
        "Persistent=yes\n"
        "\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )


def test_render_advanced_service_and_timer() -> None:
    """Shell quoting, sorted JSON-quoted environment, graphical session, and monotonic timers render accurately."""
    renderer = UnitRenderer()
    task = TaskConfig(
        name="sync-secrets",
        working_directory="/home/user/app",
        command="/usr/bin/rclone sync 'a b' c && echo \"done\"",
        environment={"Z_VAR": 'hello "world"', "A_VAR": "1"},
        use_shell=True,
        requires_graphical_session=True,
        timer=TimerConfig(
            on_calendar="Mon..Fri 09:00",
            on_boot_sec=120,
            on_unit_active_sec=3600,
            on_unit_inactive_sec=600,
            persistent=False,
        ),
        randomized_delay_sec=45,
    )

    service = renderer.render_service(task, "work-")
    assert service.content == (
        "[Unit]\n"
        "Description=sync-secrets\n"
        "Wants=network-online.target\n"
        "After=network-online.target\n"
        "Wants=graphical-session.target\n"
        "After=graphical-session.target\n"
        "\n"
        "[Service]\n"
        "Type=oneshot\n"
        "WorkingDirectory=/home/user/app\n"
        'Environment="A_VAR=1"\n'
        'Environment="Z_VAR=hello \\"world\\""\n'
        "ExecStart=/bin/bash -lc '/usr/bin/rclone sync '\"'\"'a b'\"'\"' c && echo \"done\"'\n"
        "\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )

    timer = renderer.render_timer(task, "work-")
    assert timer.content == (
        "[Unit]\n"
        "Description=sync-secrets timer\n"
        "\n"
        "[Timer]\n"
        "OnCalendar=Mon..Fri 09:00\n"
        "OnBootSec=120\n"
        "OnUnitActiveSec=3600\n"
        "OnUnitInactiveSec=600\n"
        "RandomizedDelaySec=45\n"
        "Persistent=no\n"
        "\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )


def test_render_all_maps_expected_filenames() -> None:
    """`render_all` produces both `.service` and `.timer` entries for every task."""
    config = CronConfig(
        task_prefix="p-",
        scheduled_tasks=[
            TaskConfig(name="one", command="/bin/true", schedule="daily"),
            TaskConfig(name="two", command="/bin/true", schedule="hourly"),
        ],
    )
    rendered = UnitRenderer().render_all(config)
    assert set(rendered) == {"p-one.service", "p-one.timer", "p-two.service", "p-two.timer"}
