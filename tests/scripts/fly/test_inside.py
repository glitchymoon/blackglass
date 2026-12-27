"""The scripts that run inside a Sprite, run here as they are sent: as `python3 -c` text."""

import hashlib
import json
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
from collections.abc import Iterator
from email.message import Message
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import httpx2
import pytest

from fly.bench import PAGE_MARK, PROBE, SERVER, SPEED
from fly.inside import probe, speed


def free_port() -> str:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return str(listener.getsockname()[1])


def inside(script: str, *arguments: str) -> dict[str, object]:
    done = subprocess.run(
        [sys.executable, "-c", script, *arguments],
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    )
    return json.loads(done.stdout.splitlines()[-1])


@pytest.fixture
def page() -> Iterator[str]:
    port = free_port()
    server = subprocess.Popen(
        [sys.executable, "-c", SERVER, port], env={"VAULT_BROKER_TOKEN": "made-up"}
    )
    try:
        inside(PROBE, "state", port)
        yield port
    finally:
        server.terminate()
        server.wait()


def test_the_page_accepts_a_form_and_says_whether_a_bearer_token_arrived(page: str) -> None:
    url = f"http://127.0.0.1:{page}/"

    assert PAGE_MARK in httpx2.get(url).text
    plain = httpx2.post(url, data={"note": "<b>hi</b>"}).text
    signed = httpx2.post(url, data={"note": "hi"}, headers={"Authorization": "Bearer x"}).text

    assert plain == "received note=&lt;b&gt;hi&lt;/b&gt; bearer=none"
    assert signed == f"received note=hi bearer={hashlib.sha256(b'Bearer x').hexdigest()}"


def test_the_state_shows_a_token_hash_and_never_the_token(page: str) -> None:
    state = inside(PROBE, "state", page)

    assert state["token_sha256"]
    assert "made-up" not in json.dumps(state)


def test_get_reads_an_address_and_reports_one_that_is_shut(page: str) -> None:
    opened = inside(PROBE, "get", f"http://127.0.0.1:{page}/")
    shut = inside(PROBE, "get", f"http://127.0.0.1:{free_port()}/")

    assert opened["status"] == 200
    assert shut == {"status": None, "body": "ConnectionRefusedError"}


def test_a_refusal_from_the_egress_proxy_is_not_a_way_out(monkeypatch: pytest.MonkeyPatch) -> None:
    headers = Message()
    headers["x-sprite-egress-error"] = "policy_denied"

    def refuse(opener: object, url: str, timeout: float) -> None:
        raise urllib.error.HTTPError(url, 403, "Forbidden", headers, None)

    monkeypatch.setattr("urllib.request.OpenerDirector.open", refuse)

    assert probe.attempt(probe.fetch_web) == {"reached": False, "detail": "PermissionError"}


def test_an_answer_with_an_error_status_is_a_way_out(monkeypatch: pytest.MonkeyPatch) -> None:
    def answer(opener: object, url: str, timeout: float) -> None:
        raise urllib.error.HTTPError(url, 500, "Oops", Message(), None)

    monkeypatch.setattr("urllib.request.OpenerDirector.open", answer)

    assert probe.attempt(probe.fetch_web) == {"reached": True, "detail": "HTTP 500"}


@pytest.mark.parametrize(
    ("error", "reached"),
    [
        (urllib.error.URLError(ssl.SSLCertVerificationError()), True),
        (ssl.SSLCertVerificationError(), True),
        (urllib.error.URLError(socket.gaierror()), False),
        (TimeoutError(), False),
    ],
)
def test_only_an_answer_counts_as_reached(error: Exception, reached: bool) -> None:
    def fail() -> str:
        raise error

    assert probe.attempt(fail)["reached"] is reached


class Redirects(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(302)
        # Nothing listens there, so following it would fail.
        self.send_header("Location", "http://127.0.0.1:1/")
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        return


def test_a_redirect_is_a_way_out_even_if_it_leads_nowhere(monkeypatch: pytest.MonkeyPatch) -> None:
    with HTTPServer(("127.0.0.1", 0), Redirects) as server:
        threading.Thread(target=server.handle_request, daemon=True).start()
        monkeypatch.setattr(probe, "DRILL_URL", f"http://127.0.0.1:{server.server_port}/")

        assert probe.attempt(probe.fetch_web) == {"reached": True, "detail": "HTTP 302"}


@pytest.mark.parametrize(
    ("replies", "reached", "unclear"),
    [
        ({"8.8.8.8": (1, 0)}, True, False),
        ({"8.8.8.8": (0, 5), "1.1.1.1": (2, 0)}, True, False),
        ({}, False, False),
        # Only a real server's own reply is missing at an address where none can be.
        ({"8.8.8.8": (0, 5)}, False, True),
        ({"8.8.8.8": (0, 2), probe.NOBODY: (0, 5)}, False, True),
        ({"8.8.8.8": (0, 5), "1.1.1.1": (0, 5), probe.NOBODY: (0, 5)}, False, False),
    ],
)
def test_an_empty_dns_reply_is_blocked_only_if_the_platform_wrote_it(
    monkeypatch: pytest.MonkeyPatch,
    replies: dict[str, tuple[int, int]],
    reached: bool,
    unclear: bool,
) -> None:
    monkeypatch.setattr(probe, "query_dns", replies.get)

    result = probe.attempt(probe.ask_public_resolver)

    assert result["reached"] is reached
    assert result.get("unclear", False) is unclear


FAKE_SERVER = f"""#!{sys.executable}
import json, sys
from http.server import BaseHTTPRequestHandler, HTTPServer

class Model(BaseHTTPRequestHandler):
    def do_GET(self):
        self.reply({{}})
    def do_POST(self):
        asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert asked["chat_template_kwargs"] == {{"enable_thinking": False}}
        choice = {{"message": {{"content": "[]"}}, "finish_reason": "stop"}}
        self.reply({{"choices": [choice], "usage": {{"prompt_tokens": 7, "completion_tokens": 1}}}})
    def reply(self, body):
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
    def log_message(self, *args):
        pass

HTTPServer(("127.0.0.1", int(sys.argv[sys.argv.index("--port") + 1])), Model).serve_forever()
"""


def test_speed_times_a_model_server(tmp_path: Path) -> None:
    server = tmp_path / "llama-server"
    server.write_text(FAKE_SERVER)
    server.chmod(0o700)
    started = time.monotonic()

    timed = inside(SPEED, str(server), "model.gguf", free_port(), "a made-up document")

    assert timed["answered"] is True
    assert timed["finish"] == "stop"
    assert timed["prompt_tokens"] == 7
    assert isinstance(timed["answer_seconds"], float)
    assert timed["answer_seconds"] < time.monotonic() - started


@pytest.mark.parametrize(
    ("text", "counts"),
    [
        ('["the only hospital"]', True),
        ('```json\n["a"]\n```', True),
        ("[]", True),
        ("[123, null]", False),
        ('{"a": 1}', False),
        ('["cut o', False),
    ],
)
def test_only_a_whole_list_of_phrases_is_an_answer(text: str, counts: bool) -> None:
    assert speed.lists_phrases(text) is counts


def test_speed_says_why_a_server_did_not_start(tmp_path: Path) -> None:
    server = tmp_path / "llama-server"
    server.write_text(f"#!{sys.executable}\nraise SystemExit('no such model')\n")
    server.chmod(0o700)

    with pytest.raises(subprocess.CalledProcessError) as failure:
        inside(SPEED, str(server), "model.gguf", free_port(), "a made-up document")

    assert "no such model" in failure.value.stderr
