"""Ask, run the chosen checks, and always clean up."""

import argparse
import contextlib
import secrets
import signal
from collections.abc import Callable, Mapping, Sequence
from types import FrameType

import httpx2

from .api import ApiError, Clock, Redactor, Sprites
from .bench import Bench, Verdict
from .checks import CHECKS, LLAMA_BUILD, MODEL_FILE
from .run import CLEANUP_SECONDS, PREFIX, Run

AUTH_VARIABLE = "SPRITES_TOKEN"
INTERRUPTED = 130


def plan(run: Run, chosen: Sequence[str]) -> str:
    lines = [
        "This creates, in the organization of your token:",
        f"  Sprites named {run.label}-*, at most two at a time",
    ]
    if {"reachable", "separate"} & set(chosen):
        lines.append(
            f"  temporary service grants limited to the label {run.label}; for reachable, one "
            "opens a test page to the internet for a few seconds"
        )
    if "lifecycle" in chosen:
        lines.append("  a weaker copy of your token, which stops working after 15 minutes")
    if "speed" in chosen:
        lines.append(f"  downloads of llama.cpp {LLAMA_BUILD} and {MODEL_FILE} (3 GB) in a Sprite")
    lines.append(
        "All of it is deleted at the end. Sprites are billed by the second while awake, at most "
        "about $0.50 an hour each at full use."
    )
    return "\n".join(lines)


def exit_code(verdicts: Sequence[Verdict]) -> int:
    if "FAIL" in verdicts:
        return 1
    return 2 if "UNKNOWN" in verdicts or not verdicts else 0


def run_checks(bench: Bench, chosen: Sequence[str]) -> None:
    for name in chosen:
        try:
            CHECKS[name](bench)
        except Exception as error:  # one broken check must not stop the others
            bench.report(name, "UNKNOWN", f"could not run: {type(error).__name__}: {error}")
        try:
            bench.drop_copy()
        except Exception as error:  # cleanup tries again
            bench.say(f"could not delete the copy yet: {error}")


class Interrupts:
    """Turns the first signal into one KeyboardInterrupt, and every later one into nothing.

    A closed terminal can send several at once, and none may stop the cleanup.
    """

    def __init__(self) -> None:
        self._off = False

    def off(self) -> None:
        self._off = True

    def __call__(self, number: int, frame: FrameType | None) -> None:
        if not self._off:
            self._off = True
            raise KeyboardInterrupt


def main(
    arguments: Sequence[str],
    *,
    environment: Mapping[str, str],
    http: httpx2.Client,
    public: httpx2.Client,
    clock: Clock,
    ask: Callable[[str], str],
    show: Callable[[str], None],
) -> int:
    """Run the command line, returning 0 for all PASS, 1 for any FAIL and 2 otherwise."""
    redact = Redactor()

    def say(text: str) -> None:
        # When the terminal was closed, cleaning up still matters.
        with contextlib.suppress(OSError, ValueError):
            show(redact(text))

    parser = argparse.ArgumentParser(
        prog="python -m scripts.fly", description="Check what Blackglass needs from Fly.io Sprites."
    )
    parser.add_argument("check", choices=["all", *CHECKS])
    parser.add_argument("--yes", action="store_true", help="create without asking")
    options = parser.parse_args(arguments)
    token = environment.get(AUTH_VARIABLE, "")
    if not token:
        say(f"Set {AUTH_VARIABLE} to a Sprites token first. See docs/fly-checks.md.")
        return 2

    api = Sprites(http, token, redact, clock)
    run = Run(api, clock, secrets.token_hex(4))
    chosen = list(CHECKS) if options.check == "all" else [options.check]

    try:
        others = api.list_sprites()
    except ApiError as error:
        say(f"Cannot list Sprites, so nothing was created: {error}")
        return 2
    if any(str(s.get("name")).startswith(run.label) for s in others):
        say("The random name for this run is taken, so nothing was created. Run it again.")
        return 2
    left = [str(s.get("name")) for s in others if str(s.get("name")).startswith(PREFIX)]
    if left:
        say(f"Left over from an earlier run, delete them yourself: {', '.join(left)}")
    if len(others) > 1:
        say(f"You have {len(others)} Sprites; the Free plan allows 3 in all.")
    say(plan(run, chosen))
    if not options.yes:
        try:
            agreed = ask("Continue? [y/N] ").strip().lower() == "y"
        except (EOFError, KeyboardInterrupt):
            agreed = False
        if not agreed:
            say("Nothing created.")
            return 2

    bench = Bench(
        run, api, public, clock, redact, lambda child: Sprites(http, child, redact, clock), say
    )
    # Closing the terminal or `kill` should clean up like Ctrl-C does.
    interrupts = Interrupts()
    signals = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
    previous = {number: signal.signal(number, interrupts) for number in signals}
    interrupted = False
    try:
        run_checks(bench, chosen)
        interrupts.off()
    except KeyboardInterrupt:
        interrupted = True
        say("Interrupted.")
    finally:
        interrupts.off()
        minutes = CLEANUP_SECONDS // 60
        if left := run.left():
            say(f"Cleaning up, for at most about {minutes} minutes: {', '.join(left)}")
        problems = run.cleanup()
        for problem in problems:
            say(f"NOT REMOVED: {problem}")
        if not problems:
            say("Nothing from this run is left.")
        for number, handler in previous.items():
            signal.signal(number, handler)
    if interrupted:
        return INTERRUPTED
    code = exit_code([result.verdict for result in bench.results])
    return code or (1 if problems else 0)
