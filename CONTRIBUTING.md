# Contributing

## Setup

Install the tools in the [README](README.md#quick-start), then `just setup`. It fetches
Python 3.12, installs dependencies into `.venv` and installs the git hooks.

## Making a change

1. Create a branch, or a worktree with `just wt <name>`.
2. Keep `just check` passing. CI runs the same command.
3. Open a pull request.

A change to `contracts/` needs the agreement of both owners, broker and vault.

Use made-up data only. Never put real client documents, names or credentials in the repository,
in tests, or in an issue.

Code rules: [FastAPI](.claude/rules/fastapi.md) and
[comments and docstrings](.claude/rules/comments.md). They apply to people too.

## Git hooks

- **pre-commit**: Ruff format check and lint on staged Python files, Gitleaks on staged changes.
  `just fix` repairs most findings.
- **pre-push**: refuses a push that updates or deletes `main`.

**The very first push** needs nothing special: `git push -u origin main` is allowed while the
remote has no `main` yet, and blocked from then on. The hook is a local reminder, so also
protect `main` in the repository settings.

## Ports

Each worktree gets its own pair of ports, derived from its path, and `just dev` prints them.
Set your own from the shell: `BROKER_PORT=9000 VAULT_PORT=9001 just dev`.

## Worktrees

`just wt <name>` runs `claude --worktree <name>`, which creates `.claude/worktrees/<name>` on
branch `worktree-<name>` and copies your `.env` into it. Claude Code needs you to have trusted
the repository once by running `claude` in it. Approvals you save in any worktree go to the
main checkout's `.claude/settings.local.json` and apply to all of them.

`just wt-clean` lists every worktree with the reason it is kept, then asks before removing the
rest. It only looks in `.claude/worktrees/` and T3's folder for this repository, and only
removes worktrees that are clean, unlocked, merged
into `main` and free of ignored files that could not be rebuilt. For a squash-merged
branch it asks GitHub through `gh` whether a merged pull request holds exactly that commit. Git may
then keep the local branch, which you can delete yourself.

A locked worktree is kept. Claude Code leaves the lock behind after a `claude -p` run; once
nothing is using the worktree, `git worktree unlock <path>` releases it.

### T3 Code

Add the repository folder as a project, then import the actions from `t3.json` under **Settings →
Projects → Actions**. By default each new thread then gets its own worktree in
`~/.t3/worktrees/blackglass/`, and `just setup` runs there before the agent begins. There are also
Run, Check and Fix actions. Your own T3 settings win over `t3.json`. Codex and other agents start from `AGENTS.md`, which
points to the same rules as Claude Code.

T3 does not read `.worktreeinclude`, so copy your `.env` into a T3 worktree yourself if you need it.

### Before cleaning up

Close any session in a worktree before cleaning: a new worktree with no changes yet looks the
same as a finished one.
