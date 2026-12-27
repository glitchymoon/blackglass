"""Runs inside a check Sprite: load the model in llama-server and time one answer.

Usage: `speed.py SERVER MODEL PORT DOCUMENT`. The checks send this file to the Sprite, so it
uses only the standard library.
"""

import http.client
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import cast

QUESTION = (
    "List the phrases in this document that could identify a client, "
    "as a JSON array of strings.\n\n"
)
LOAD_SECONDS = 420


def request(port: int, method: str, path: str, body: str = "") -> tuple[int, bytes]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=300)
    try:
        connection.request(method, path, body, {"Content-Type": "application/json"})
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


def wait_until_loaded(server: subprocess.Popen[bytes], port: int, log: Path) -> None:
    deadline = time.monotonic() + LOAD_SECONDS
    while server.poll() is None and time.monotonic() < deadline:
        try:
            if request(port, "GET", "/health")[0] == 200:
                return
        except OSError:
            pass
        time.sleep(0.5)
    tail = log.read_text(errors="replace")[-600:]
    raise SystemExit(f"llama-server did not become ready: {tail}")


def lists_phrases(text: str) -> bool:
    text = text.strip().removeprefix("```json").removeprefix("```").removesuffix("```")
    try:
        answer: object = json.loads(text)
    except ValueError:
        return False
    return isinstance(answer, list) and all(
        isinstance(phrase, str) for phrase in cast("list[object]", answer)
    )


def measure(binary: str, model: str, port: int, document: str) -> dict[str, object]:
    log = Path(tempfile.mkdtemp()) / "llama-server.log"
    started = time.monotonic()
    with log.open("wb") as output:
        server = subprocess.Popen(
            [binary, "--model", model, "--host", "127.0.0.1", "--port", str(port), "-c", "8192"],
            stdout=output,
            stderr=subprocess.STDOUT,
        )
    try:
        wait_until_loaded(server, port, log)
        load_seconds = time.monotonic() - started
        body = {
            "messages": [{"role": "user", "content": QUESTION + document}],
            "max_tokens": 512,
            "temperature": 0,
            "chat_template_kwargs": {"enable_thinking": False},
        }
        asked = time.monotonic()
        status, raw = request(port, "POST", "/v1/chat/completions", json.dumps(body))
        answer_seconds = time.monotonic() - asked
        if status != 200:
            raise SystemExit(f"llama-server answered {status}")
        answer = json.loads(raw)
    finally:
        server.terminate()
        server.wait()
    cpuinfo = Path("/proc/cpuinfo")
    flags = cpuinfo.read_text().split() if cpuinfo.exists() else []
    choice = answer["choices"][0]
    content = str(choice["message"].get("content") or "")
    return {
        "load_seconds": load_seconds,
        "answer_seconds": answer_seconds,
        "prompt_tokens": answer["usage"]["prompt_tokens"],
        "answer_tokens": answer["usage"]["completion_tokens"],
        "finish": choice["finish_reason"],
        "answered": choice["finish_reason"] == "stop" and lists_phrases(content),
        "cpus": os.cpu_count(),
        "avx512": "avx512f" in flags,
    }


if __name__ == "__main__":
    binary, model, port, document = sys.argv[1:]
    print(json.dumps(measure(binary, model, int(port), document)))
