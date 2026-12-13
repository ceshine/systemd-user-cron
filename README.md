# systemd-user-cron (`ucron`)

Declarative YAML-driven CLI for managing user-level `systemd` `.service` and `.timer` units in `~/.config/systemd/user/`.

This is a Python version of [ceshine/ansible-systemd-user-cron](https://github.com/ceshine/ansible-systemd-user-cron).

## Quick Start

1. Copy the example configuration to `task_configs/default.yml` (ignored by git):
   ```bash
   cp task_configs/tasks.yml.example task_configs/default.yml
   ```
2. Validate your configuration:
   ```bash
   uv run ucron validate
   ```
3. Preview unit diffs and planned systemd changes:
   ```bash
   uv run ucron diff
   ```
4. Apply changes:
   ```bash
   uv run ucron apply
   ```
5. Inspect configured tasks and live systemd timer status:
   ```bash
   uv run ucron status
   ```

## Commands

| Command | Description |
| :--- | :--- |
| `ucron validate` | Validate YAML configuration without modifying disk or systemd. |
| `ucron list` | Display a Rich table of configured tasks from YAML. |
| `ucron status` | Compare configured tasks against live `systemd --user` timers/services (including drift and orphans). Pass `--all` to also view unmanaged user timers. |
| `ucron diff` | Show unified diffs of unit files, orphan removals, and timer changes without side effects. |
| `ucron apply` | Render units, clean up orphaned `<task_prefix>*` units, reload systemd if needed, and enable/start timers. Use `--check` for a dry run. |
| `ucron logs <task>` | View `journalctl --user` logs for a task's service (`-n/--lines`, `-f/--follow`). |
| `ucron run <task>` | Manually trigger a task's service via `systemctl --user start` (`--no-block` supported). |

## Configuration

By default, `ucron` looks for config files in this order:
1. Explicit `-c` / `--config` flags (repeatable; later files override overlapping keys from earlier ones)
2. `$UCRON_CONFIG` environment variable (colon-separated paths supported)
3. `./task_configs/default.yml` in the current directory

You can also override `task_prefix` via `--task-prefix`.

See [task_configs/tasks.yml.example](./task_configs/tasks.yml.example) for the full YAML schema (compatible with `ansible-systemd-user-cron`).
