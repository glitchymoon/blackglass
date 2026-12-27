"""Run one app with auto-reload on a port that belongs to this worktree.

Usage: `python scripts/dev.py broker|vault`. Set `BROKER_PORT` or `VAULT_PORT` to choose a port.
"""

import hashlib
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path

import uvicorn

import broker.settings
import vault.settings

ROOT = Path(__file__).resolve().parents[1]
APPS = {"broker": broker.settings.Settings, "vault": vault.settings.Settings}
FIRST_PORT = 20_000
SLOTS = 5_000


def worktree_slot(current: str, worktrees: Iterable[str], slots: int = SLOTS) -> int:
    """Give each worktree path its own slot, stable unless two paths hash alike."""
    taken: set[int] = set()
    for path in sorted({current, *worktrees}):
        slot = int.from_bytes(hashlib.sha256(path.encode()).digest()[:4]) % slots
        while slot in taken:
            slot = (slot + 1) % slots
        taken.add(slot)
        if path == current:
            return slot
    raise AssertionError("unreachable: current is always in the set")


def default_port(app: str, current: str, worktrees: Iterable[str]) -> int:
    """Derive the port: each slot owns one port per app."""
    return FIRST_PORT + worktree_slot(current, worktrees) * len(APPS) + list(APPS).index(app)


def list_worktrees() -> list[str]:
    out = subprocess.run(
        ["git", "-C", str(ROOT), "worktree", "list", "--porcelain", "-z"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return [f.removeprefix("worktree ") for f in out.split("\0") if f.startswith("worktree ")]


def main(app: str) -> None:
    # Not from .env: that file is copied into every worktree, so a port there would collide.
    # pydantic-settings accepts _env_file, but it is not in the generated signature.
    settings = APPS[app](_env_file=None)  # pyright: ignore[reportCallIssue]
    port = settings.port or default_port(app, str(ROOT), list_worktrees())
    print(f"{app}: http://{settings.host}:{port}  (health: /health)", flush=True)
    uvicorn.run(
        f"{app}.app:create_app",
        factory=True,
        host=settings.host,
        port=port,
        reload=True,
        # Open AI connections would otherwise hold up a stop, and with it the removal of vaults.
        timeout_graceful_shutdown=5,
        reload_dirs=[str(ROOT / app / "src"), str(ROOT / "contracts" / "src")],
    )


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in APPS:
        sys.exit(f"usage: dev.py {'|'.join(APPS)}")
    main(sys.argv[1])
