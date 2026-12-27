"""How `just demo` cleans up after itself."""

import signal
import socket
import subprocess
import sys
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


def test_the_demo_starts_beside_an_unfilled_env_file(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text((demo.ROOT / ".env.example").read_text())
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = str(probe.getsockname()[1])
    process = subprocess.Popen(
        [sys.executable, str(demo.ROOT / "scripts" / "demo.py"), "--port", port],
        cwd=tmp_path,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        assert process.stdout
        assert process.stdout.readline() == "\n", process.stdout.read()
        assert process.stdout.readline().startswith("Blackglass demo.")
        assert process.stdout.readline() == "\n"
        assert process.stdout.readline().startswith(f"Open http://localhost:{port} ")
        process.send_signal(signal.SIGTERM)
        assert process.wait(20) == 0
    finally:
        process.kill()
        process.communicate()
