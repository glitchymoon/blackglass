"""Remove finished worktrees from the Claude Code and T3 Code folders, keeping any that hold work.

A worktree is removed only if it is clean, its branch is merged into main, and it holds no
ignored file that could not be rebuilt. Git is never asked to force anything.
"""

import argparse
import filecmp
import subprocess
from dataclasses import dataclass
from pathlib import Path

REBUILDABLE = {".venv", "__pycache__", ".pytest_cache", ".ruff_cache", ".DS_Store"}
MAIN_REFS = ("refs/heads/main", "refs/remotes/origin/main")


@dataclass
class Worktree:
    path: Path
    branch: str | None
    locked: bool
    missing: bool


def git(directory: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(directory), *args], check=False, capture_output=True, text=True
    )


def git_output(directory: Path, *args: str) -> str:
    result = git(directory, *args)
    result.check_returncode()
    return result.stdout


def list_worktrees(directory: Path) -> list[Worktree]:
    """List worktrees of the repository, main checkout first."""
    out = git_output(directory, "worktree", "list", "--porcelain", "-z")
    worktrees: list[Worktree] = []
    # With -z, fields end in one NUL and records in two.
    for record in filter(None, out.split("\0\0")):
        fields: dict[str, str] = {}
        for line in record.split("\0"):
            key, _, value = line.partition(" ")
            fields[key] = value
        branch = fields.get("branch")
        worktrees.append(
            Worktree(
                path=Path(fields["worktree"]),
                branch=branch.removeprefix("refs/heads/") if branch else None,
                locked="locked" in fields,
                missing="prunable" in fields,
            )
        )
    return worktrees


def pull_request_merged(worktree: Worktree) -> bool:
    """Whether GitHub merged a pull request holding exactly this commit.

    A squash merge leaves the branch's own commits out of main, so git alone cannot tell.
    """
    head = git_output(worktree.path, "rev-parse", "HEAD").strip()
    try:
        result = subprocess.run(
            [
                *("gh", "pr", "list", "--state", "merged", "--base", "main"),
                *("--head", str(worktree.branch), "--json", "headRefOid", "--jq", ".[].headRefOid"),
            ],
            check=False,
            capture_output=True,
            text=True,
            cwd=worktree.path,
        )
    except FileNotFoundError:
        return False
    return result.returncode == 0 and head in result.stdout.split()


def lost_ignored_files(worktree: Path, main: Path) -> list[str]:
    """Ignored files that removal would destroy and nothing could bring back."""
    out = git_output(worktree, "status", "--porcelain", "-z", "--ignored=matching")
    lost: list[str] = []
    for entry in out.split("\0"):
        if not entry.startswith("!! "):
            continue
        name = entry.removeprefix("!! ").rstrip("/")
        if Path(name).name in REBUILDABLE:
            continue
        here, there = worktree / name, main / name
        # An untouched copy of a main checkout file, such as .env, is not lost.
        if here.is_file() and there.is_file() and filecmp.cmp(here, there, shallow=False):
            continue
        lost.append(name)
    return lost


def agent_worktree_homes(main: Path) -> tuple[Path, Path]:
    return (
        (main / ".claude" / "worktrees").resolve(),
        (Path.home() / ".t3" / "worktrees" / main.name).resolve(),
    )


def has_edits_hidden_from_status(worktree: Path) -> bool:
    """Whether a file is marked so that `git status` would not report edits to it."""
    # Lower case means assume-unchanged, S means skip-worktree.
    return any(
        (line[:1].islower() or line[:1] == "S") and (worktree / line[2:]).exists()
        for line in git_output(worktree, "ls-files", "-v", "-z").split("\0")
    )


def keep_reason(worktree: Worktree, main: Path, current: Path) -> str | None:
    """Say why a worktree must stay, or return None if it is safe to remove."""
    path = worktree.path.resolve()
    if not any(path.is_relative_to(home) for home in agent_worktree_homes(main)):
        return "not in a Claude Code or T3 Code worktree folder"
    if worktree.locked:
        return "locked, possibly in use"
    if worktree.missing:
        return "directory is missing; see `git worktree prune`"
    if current.is_relative_to(path):
        return "you are inside it"
    if worktree.branch is None:
        return "detached HEAD, possibly mid-rebase"
    if git_output(worktree.path, "status", "--porcelain", "--untracked-files=all"):
        return "uncommitted or untracked files"
    if has_edits_hidden_from_status(worktree.path):
        return "files marked so that git hides their edits"
    if not any(
        git(worktree.path, "merge-base", "--is-ancestor", "HEAD", ref).returncode == 0
        for ref in MAIN_REFS
    ) and not pull_request_merged(worktree):
        return "commits not merged into main"
    if lost := lost_ignored_files(worktree.path, main):
        return f"ignored files would be lost: {', '.join(lost)}"
    return None


def clean(directory: Path, *, assume_yes: bool) -> int:
    """Report every linked worktree, then remove the safe ones after confirmation."""
    current = directory.resolve()
    main, *linked = list_worktrees(current)
    removable: list[Worktree] = []
    for worktree in linked:
        if reason := keep_reason(worktree, main.path, current):
            print(f"keep    {worktree.path}  ({reason})")
        else:
            removable.append(worktree)
    if not removable:
        print("Nothing to remove.")
        return 0

    for worktree in removable:
        print(f"remove  {worktree.path}  (branch {worktree.branch})")
    if not assume_yes and not confirmed():
        print("Nothing removed.")
        return 0

    failed = 0
    for worktree in removable:
        # The answer may have taken a while; look again before deleting.
        if reason := keep_reason(worktree, main.path, current):
            print(f"keep    {worktree.path}  ({reason})")
            continue
        result = git(main.path, "worktree", "remove", str(worktree.path))
        if result.returncode != 0:
            print(f"failed  {worktree.path}: {result.stderr.strip()}")
            failed = 1
            continue
        print(f"removed {worktree.path}")
        # -d refuses to delete a branch with unmerged commits.
        deleted = git(main.path, "branch", "-d", str(worktree.branch))
        if deleted.returncode != 0:
            print(f"kept branch {worktree.branch}: {deleted.stderr.strip()}")
    return failed


def confirmed() -> bool:
    try:
        return input("Remove these? [y/N] ").strip().lower() == "y"
    except EOFError:
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description="Remove finished agent worktrees.")
    parser.add_argument("--yes", action="store_true", help="remove without asking")
    return clean(Path.cwd(), assume_yes=parser.parse_args().yes)


if __name__ == "__main__":
    raise SystemExit(main())
