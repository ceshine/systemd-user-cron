# AGENTS.md

## Project Overview

`systemd-user-cron` (CLI command: `ucron`) is a pure-Python, config-driven CLI for managing user-level `systemd` `.service` and `.timer` units in `~/.config/systemd/user/`.

It ports the declarative YAML workflow of `ansible-systemd-user-cron` to Python while adding rich inspection tables (comparing configured tasks against live `systemd --user` state) and daily command shortcuts (diff, apply, status, logs, manual run).

### Domain & Design Conventions

- **Config Schema Compatibility:** Preserve compatibility with the YAML schema (`task_prefix`, `scheduled_tasks`, `schedule` vs. `timer` mutual exclusivity, `working_directory`, `environment`, `use_shell`, `requires_graphical_session`, and defaults `randomized_delay_sec=30`, `persistent=True`), including layering multiple config files when specified.
- **Validation First:** Validate all configuration early via Pydantic models before rendering templates, writing files, or calling `systemctl`.
- **Unit Templates:** Render `.service` and `.timer` units with standard Jinja2 templates (no Ansible-specific filters).
- **Safe Orphan Management:** Scope unit discovery strictly to `<task_prefix>*`. Stop and disable orphaned `.timer` units before removing orphaned unit files. Never modify or delete unrelated units.
- **Idempotency & Dry Runs:** Repeated `apply` runs should converge with no unnecessary writes or reloads. Support dry-run / diff inspection (`--check` / `diff`) with zero filesystem or systemd side effects. Only invoke `systemctl --user daemon-reload` when unit files change, and reload before enabling/starting timers.
- **Systemd Boundary:** Encapsulate all `systemctl --user` and `journalctl --user` subprocess interactions behind a small, injectable interface/protocol (e.g., `SystemdClient`) so planning, diffing, orphan detection, and status rendering are fully unit-testable without a live systemd daemon.

## Philosophy

### Core Beliefs

- **Incremental progress over big bangs** - Small changes that compile and pass tests
- **Learning from existing code** - Study and plan before implementing
- **Pragmatic over dogmatic** - Adapt to project reality
- **Clear intent over clever code** - Be boring and obvious

### Simplicity Means

- Single responsibility per function/class
- Avoid premature abstractions
- No clever tricks - choose the boring solution
- If you need to explain it, it's too complex

## Decision Framework

When multiple valid approaches exist, choose based on:

1. **Testability** - Can I easily test this?
2. **Readability** - Will someone understand this in 6 months?
3. **Consistency** - Does this match project patterns?
4. **Simplicity** - Is this the simplest solution that works?
5. **Reversibility** - How hard to change later?

## Technical Standards

### Architecture Principles

- **Composition over inheritance** - Use dependency injection
- **Interfaces over singletons** - Enable testing and flexibility
- **Explicit over implicit** - Clear data flow and dependencies
- **Test-driven when possible** - Never disable tests, fix them

### Error Handling

- Fail fast with descriptive messages
- Include context for debugging
- Handle errors at appropriate level
- Never silently swallow exceptions

### Type Hinting & Validation

- **Comprehensive Typing:** Use type hints for all function signatures and class members. Use modern Python 3.14+ typing syntax (e.g., `list[str]` instead of `List[str]`, `str | None` instead of `Optional[str]`).
- **Data Validation:** Use Pydantic for YAML configuration validation, defaults, and structured domain models.
- **Type Checking (`ty`):** Aim for code that passes `ty check` cleanly with minimal `# ty: ignore` comments. Configuration lives under `[tool.ty.*]` in `pyproject.toml` (including `strict-generic-narrowing`, `unused-ignore-comment`, `possibly-unresolved-reference`, `unused-coroutine`, and `unsound-return`). Keep ignore comments narrow and remove unused ones.

### Logging Standards

- **Standard Logger:** Initialize loggers as `LOGGER = logging.getLogger(__name__)` at module level (see module-level naming under Code Style Guidelines).
- **Contextual Info:** Use the logger to provide context during long-running operations or errors, but avoid excessive debug logging in production paths.

### CLI & User Interface

- **Entrypoint:** Expose the CLI as `ucron` via `[project.scripts]` in `pyproject.toml`.
- **Typer:** Use `typer` for creating the CLI application and sub-commands.
- **Rich:** Use `rich` for formatting terminal output (config/systemd status tables, diffs, status indicators, and errors).

### Testing Strategy

- **Pytest:** Use `pytest` for all testing. Organize tests in a `tests/` directory mirroring the structure of the Python package.
- **Fixtures:** Use pytest fixtures (including `tmp_path`) for config files, rendered unit directories, and fake systemd state.
- **Isolation:** Inject fakes/mocks for `systemctl --user` and `journalctl --user` calls so unit tests never touch the user's real `~/.config/systemd/user/` directory or live systemd daemon.

### Code Style Guidelines

When writing or modifying Python code, you **MUST** adhere to the PEP-8 style guide. Pay particular attention to:

- Naming conventions and whitespace (see the module-level override below).
- **Module-level names (project convention, overrides PEP-8 defaults):**
  - Use `UPPER_SNAKE_CASE` for every module-level singleton instance, not only constants:
    e.g. `LOGGER = logging.getLogger(__name__)`, `APP = typer.Typer(...)`, `CONSOLE = Console()`.
    This is deliberate; do not rename them to lowercase.
  - Reference them by that name everywhere, including decorators (`@APP.command()`) and tests
    (`CliRunner().invoke(APP, ...)`).
  - Type aliases stay `CapWords` (e.g. `ConfigOption = Annotated[...]`, `PageLoader = Callable[...]`).
- **Pathlib:** Always use `pathlib.Path` for file and directory operations instead of `os.path` or string manipulations.
- **Import Grouping:** Imports should be grouped in the following order, with a blank line separating each group:
    1.  Standard library imports (e.g., `pathlib`, `subprocess`, `json`)
    2.  Third-party imports (e.g., `jinja2`, `pydantic`, `rich`, `typer`, `yaml`)
    3.  Local application imports

    Within each group, the order is set by `lort`, which the pre-commit hook runs (`uvx prek run --files <files>`
    applies it before committing). Don't sort imports by hand or with ruff: ruff's `I001` rule orders imports
    differently from `lort` and is disabled via `extend-ignore = ["I001"]` under `[tool.ruff.lint]` in
    `pyproject.toml`.
- **Docstrings:** Follow Google's Python style guide for docstrings strictly. Even when the function signature contains type annotations, include the parameter and return type information in the docstring.

## Python Environment (UV)

This project uses `uv` for Python setup and dependency management.

- **Sync Environment:** `uv sync --frozen` (creates/updates virtualenv from lockfile).
- **Run Scripts/Tools:** Always prefix runtime commands with `uv run` (e.g., `uv run ucron --help`, `uv run pytest`).
- **Add Dependencies:** Use `uv add <package>` or `uv add --dev <package>`.
- **Linting & Formatting:** Use the `ruff` version pinned in `uv.lock` (from the `dev` dependency group), the same one CI runs:
  - `uv run --frozen ruff check .` (Linting; `pyproject.toml` enables `ARG` unused-argument checks and ignores `I001`)
  - `uv run --frozen ruff format .` (Formatting; `line-length = 120` is set under `[tool.ruff]` in `pyproject.toml`)
  - Fallback: only if the locked `ruff` is not available locally (e.g., the `dev` group cannot be synced), use `uvx ruff check .` and `uvx ruff format .`. Note that `uvx` runs the latest `ruff` release, whose default rules may differ from the locked version CI uses.
- **Type Checking:** Use the `ty` version pinned in `uv.lock` (from the `dev` dependency group):
  - `uv run --frozen ty check`
  - Fallback: if `ty` is not yet in `dev` dependencies / `uv.lock`, use `uvx ty check`.

Pre-Submission Check:

- Before submitting for review, always run the lint and format commands above (locked `ruff` first, `uvx ruff` as the fallback) and sort imports via `uvx prek run --files <files>` when modifying imports.
- Run type checks with `uv run --frozen ty check` (`uvx ty check` as the fallback).
- Ensure all tests pass with `uv run pytest`.

Guidelines for commands and CI:

- Always prefix runtime commands with `uv run`.
- Do not use `pip`, `poetry`, or `venv` directly.
