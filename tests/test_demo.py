"""How `just demo` cleans up after itself."""

import signal
import socket
import subprocess
import sys
from pathlib import Path

import pytest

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
        output, _ = process.communicate(timeout=20)
        assert process.returncode == 0, output
    finally:
        process.kill()
        process.communicate()


@pytest.mark.parametrize("number", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP])
def test_a_stop_while_the_server_starts_is_kept_for_it(number: signal.Signals) -> None:
    code = f"""
import asyncio, os, signal, uvicorn, demo
signal.signal(signal.SIGINT, signal.default_int_handler)  # a background job ignores it
signal.signal(signal.SIGTERM, demo.leave)
signal.signal(signal.SIGHUP, demo.hang_up)

async def app(scope, receive, send):
    raise AssertionError

def loop_factory():
    os.kill(os.getpid(), {number:d})  # the loop is about to start, and Uvicorn is not ready yet
    return asyncio.new_event_loop()

config = uvicorn.Config(app, port=0, lifespan="off", log_level="info")
config.get_loop_factory = lambda: loop_factory
signal.pthread_sigmask(signal.SIG_BLOCK, demo.STOP_SIGNALS)
try:
    demo.Server(config).run()
except KeyboardInterrupt:
    pass
"""
    done = subprocess.run(
        [sys.executable, "-c", code],
        cwd=demo.ROOT / "scripts",
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert "Finished server process" in done.stderr, "it stopped in order"
