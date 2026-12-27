# Blackglass: guide for Claude Code

Employees use their own AI tool on confidential files, and the AI sees only text the employee
approved. This is a hackathon prototype that has not been deployed or connected to Box yet.

## Layout

| Path | What it is |
| --- | --- |
| `broker/` | MCP endpoint, login, file fetch, vault lifecycle. Never opens document text, except to check a demo upload is plain text. |
| `vault/` | Sealed, one per session. Detects and masks, serves review, restores names. |
| `contracts/` | The only code both import: the API contract. |
| `docs/contract.md` | API rules, status flow, and who owns which files. Read it first. |
| `demo/` | The made-up sample all tests use. |
| `policies/` | Empty for now. |
| `scripts/` | Dev server, worktree cleanup, push guard. |
| `tests/` | All tests, one folder per package. `tests/fakes/` stands in for either side. |

A uv workspace: each of the first three is its own package with its own dependencies, sharing
one lockfile. Add a dependency with `uv add --package <name> <dependency>`.

## Commands

`just setup`, `just dev`, `just test`, `just fix`. Run `just check` before saying work is done:
it is exactly what CI runs. `just --list` shows the rest.

## Security rules

- Never log or return document text, secrets or the placeholder map outside the vault. This
  covers error responses, exception messages, URLs and telemetry.
- Tickets must not reach logs: uvicorn's access log records query strings, and it logs unhandled
  exceptions with their message. The vault's `SealedResponses` handles both; keep it outermost.
- No real client data anywhere: tests, demo files and examples use made-up samples only.
- The vault makes no outbound network calls, except the local model on loopback and the isolation
  drill, which makes the two attempts in `docs/contract.md` and sends no session data. No HTTP clients, telemetry exporters or SDKs that
  phone home in `vault/`.
- `broker` and `vault` never import each other. `tests/test_boundaries.py` enforces it.
- A change to `contracts/` needs the agreement of both owners, broker and vault.
- Never read or commit `.env` files. `.env.example` holds names, never values.

## Conventions

- Python 3.12 through uv. Ruff, Pyright (strict) and pytest must pass without new ignores.
- FastAPI rules: `.claude/rules/fastapi.md`. Comments and docstrings: `.claude/rules/comments.md`.
- Don't add a helper, setting or file until something uses it.
- Don't push to `main`. Work on a branch and open a pull request.
- Don't skip hooks with `--no-verify`.

## Worktrees

`just wt <name>` starts Claude Code in `.claude/worktrees/<name>` on branch `worktree-<name>`.
Run `just setup` there first; it gets its own `.venv` and ports. `just wt-clean` removes only
worktrees that are clean and merged, including ones T3 Code made. Don't remove worktrees by hand with `--force`.
