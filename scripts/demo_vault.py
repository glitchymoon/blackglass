"""One vault process for `just demo`. It stops when the demo that started it is gone."""

import os
import signal
import sys
import threading

import uvicorn


def stop_with_the_demo() -> None:
    # The demo holds the other end of this pipe, so it closes even if the demo is killed.
    os.read(sys.stdin.fileno(), 1)
    os.kill(os.getpid(), signal.SIGTERM)


def main() -> None:
    port, key_file, certificate_file = sys.argv[1:]
    threading.Thread(target=stop_with_the_demo, daemon=True).start()
    uvicorn.run(
        "vault.app:create_app",
        factory=True,
        host="127.0.0.1",
        port=int(port),
        log_level="warning",
        ssl_keyfile=key_file,
        ssl_certfile=certificate_file,
        timeout_graceful_shutdown=3,
    )


if __name__ == "__main__":
    main()
