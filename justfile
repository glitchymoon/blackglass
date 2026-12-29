# Show the available commands.
default:
    @just --list

# Install Python 3.12, all dependencies and the git hooks.
setup:
    uv sync --locked
    lefthook install

# Run broker and vault together, each on this worktree's port.
[parallel]
dev: dev-broker dev-vault

# Try the whole flow on this computer, with stand-ins for Box and Fly.io. Made-up files only.
[positional-arguments]
demo *args:
    uv run python scripts/demo.py "$@"

# Build the model that finds names, once per computer. Needs the internet and a minute or two.
name-model folder="~/.cache/blackglass/name-model":
    uv run --script scripts/name_model.py {{ quote(folder) }}

# Run the broker with auto-reload.
dev-broker:
    uv run python scripts/dev.py broker

# Run the vault with auto-reload.
dev-vault:
    uv run python scripts/dev.py vault

# Run the tests. Extra arguments go to pytest.
test *args:
    uv run pytest {{ args }}

# Check lint rules and formatting without changing files.
lint:
    uv run ruff check .
    uv run ruff format --check .

# Type check with Pyright.
typecheck:
    uv run pyright

# Exactly what CI runs: lockfile, lint, types, tests and a secret scan.
check: _lock-check lint typecheck test _secrets

# Fail if uv.lock no longer matches the pyproject files.
_lock-check:
    uv lock --check

# Scan the committed history for secrets.
_secrets:
    gitleaks git --redact --no-banner

# Apply automatic lint fixes and formatting.
fix:
    uv run ruff check --fix .
    uv run ruff format .

# Start Claude Code in its own worktree under .claude/worktrees/.
wt name:
    claude --worktree {{ quote(name) }}

# List the git worktrees.
wt-list:
    git worktree list

# Remove clean, merged worktrees from the Claude and T3 worktree folders. Lists them and asks first.
wt-clean *args:
    uv run python scripts/wt_clean.py {{ args }}
