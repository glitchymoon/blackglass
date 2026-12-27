"""How `just demo` cleans up after itself."""

import subprocess
from pathlib import Path

import demo


def test_a_vault_stops_when_the_demo_is_gone(tmp_path: Path) -> None:
    vault = demo.LocalVault()
    vault.token = "t" * 43
    vault.start(*demo.make_certificate(tmp_path))
    assert vault.process
    assert vault.process.stdin
    try:
        vault.process.stdin.close()  # what the system does when the demo dies
        vault.process.wait(20)
    except subprocess.TimeoutExpired:
        vault.process.kill()
        raise
