import os
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

import wt_clean


def git(directory: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(directory), *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    # Keep the developer's own git config (signing, hooks, excludes) out of the tests.
    for name in [n for n in os.environ if n.startswith("GIT_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "test@example.com")

    root = tmp_path.resolve() / "repo"
    root.mkdir()
    git(root, "init", "-b", "main")
    (root / ".gitignore").write_text(".claude/worktrees/\n.env\n.venv/\nnotes/\n")
    (root / "file.txt").write_text("base\n")
    (root / ".env").write_text("FAKE=1\n")
    git(root, "add", ".gitignore", "file.txt")
    git(root, "commit", "-m", "base")
    return root


def add_worktree(repo: Path, name: str) -> Path:
    path = repo / ".claude" / "worktrees" / name
    git(repo, "worktree", "add", "-b", f"worktree-{name}", str(path))
    return path


def commit_in(worktree: Path) -> None:
    (worktree / "file.txt").write_text("changed\n")
    git(worktree, "commit", "-am", "change")


def branches(repo: Path) -> str:
    return wt_clean.git_output(repo, "branch", "--format=%(refname:short)")


def test_removes_clean_merged_worktree_and_its_branch(repo: Path) -> None:
    done = add_worktree(repo, "done")
    commit_in(done)
    git(repo, "merge", "worktree-done")
    (done / ".venv").mkdir()
    (done / ".venv" / "python").write_text("")
    (done / ".env").write_text("FAKE=1\n")

    assert wt_clean.clean(repo, assume_yes=True) == 0

    assert not done.exists()
    assert "worktree-done" not in branches(repo)


def modify(worktree: Path) -> None:
    (worktree / "file.txt").write_text("edited\n")


def add_untracked(worktree: Path) -> None:
    (worktree / "new.txt").write_text("new\n")


def add_ignored(worktree: Path) -> None:
    (worktree / "notes").mkdir()
    (worktree / "notes" / "todo.md").write_text("only copy\n")


def change_env(worktree: Path) -> None:
    (worktree / ".env").write_text("FAKE=2\n")


def hide_edit(worktree: Path) -> None:
    git(worktree, "update-index", "--assume-unchanged", "file.txt")
    modify(worktree)


def skip_edit(worktree: Path) -> None:
    git(worktree, "update-index", "--skip-worktree", "file.txt")
    modify(worktree)


def lock(worktree: Path) -> None:
    git(worktree, "worktree", "lock", str(worktree))


def detach(worktree: Path) -> None:
    git(worktree, "checkout", "--detach")


@pytest.mark.parametrize(
    "make_unsafe",
    [
        modify,
        hide_edit,
        skip_edit,
        add_untracked,
        commit_in,
        add_ignored,
        change_env,
        lock,
        detach,
    ],
)
def test_keeps_worktree_that_holds_work(repo: Path, make_unsafe: Callable[[Path], None]) -> None:
    worktree = add_worktree(repo, "busy")
    make_unsafe(worktree)

    assert wt_clean.clean(repo, assume_yes=True) == 0

    assert worktree.exists()
    assert "worktree-busy" in branches(repo)


def fake_gh(directory: Path, monkeypatch: pytest.MonkeyPatch, merged_head: str) -> None:
    directory.mkdir()
    script = directory / "gh"
    script.write_text(f"#!/bin/sh\necho {merged_head}\n")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{directory}{os.pathsep}{os.environ['PATH']}")


def test_removes_squash_merged_worktree(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    worktree = add_worktree(repo, "squashed")
    commit_in(worktree)
    head = wt_clean.git_output(worktree, "rev-parse", "HEAD").strip()
    fake_gh(repo.parent / "bin", monkeypatch, head)

    wt_clean.clean(repo, assume_yes=True)

    assert not worktree.exists()


def test_keeps_commits_made_after_the_squash_merge(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worktree = add_worktree(repo, "continued")
    merged_head = wt_clean.git_output(worktree, "rev-parse", "HEAD").strip()
    commit_in(worktree)
    fake_gh(repo.parent / "bin", monkeypatch, merged_head)

    wt_clean.clean(repo, assume_yes=True)

    assert worktree.exists()


def test_removes_finished_t3_worktree(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(repo.parent))
    worktree = repo.parent / ".t3" / "worktrees" / "repo" / "part-1-abc"
    git(repo, "worktree", "add", "-b", "part-1", str(worktree))

    wt_clean.clean(repo, assume_yes=True)

    assert not worktree.exists()


def test_keeps_worktree_outside_the_agent_directories(repo: Path) -> None:
    elsewhere = repo.parent / "elsewhere"
    git(repo, "worktree", "add", "-b", "other", str(elsewhere))

    wt_clean.clean(repo, assume_yes=True)

    assert elsewhere.exists()


def test_keeps_the_worktree_it_runs_from(repo: Path) -> None:
    worktree = add_worktree(repo, "here")

    wt_clean.clean(worktree, assume_yes=True)

    assert worktree.exists()


def test_keeps_the_worktree_it_runs_from_after_its_folder_moved(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(repo.parent))
    home = repo.parent / ".t3" / "worktrees"
    git(repo, "worktree", "add", "-b", "part-1", str(home / "repo" / "part-1"))
    home.rename(repo.parent / "moved")
    home.symlink_to(repo.parent / "moved")

    wt_clean.clean(home / "repo" / "part-1", assume_yes=True)

    assert (home / "repo" / "part-1").exists()


def test_lists_before_asking_and_removes_nothing_without_a_yes(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    worktree = add_worktree(repo, "done")

    def answer_no(_prompt: str) -> str:
        assert f"remove  {worktree}" in capsys.readouterr().out
        return "n"

    monkeypatch.setattr("builtins.input", answer_no)
    wt_clean.clean(repo, assume_yes=False)

    assert worktree.exists()
