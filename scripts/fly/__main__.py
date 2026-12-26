"""`uv run python -m scripts.fly <check> [--yes]`, with the token in SPRITES_TOKEN."""

import os
import sys
import time

import httpx2

from .cli import main

with httpx2.Client() as http, httpx2.Client() as public:
    code = main(
        sys.argv[1:],
        environment=os.environ,
        http=http,
        public=public,
        clock=time,
        ask=input,
        show=lambda line: print(line, flush=True),
    )
sys.exit(code)
