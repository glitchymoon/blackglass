"""The six checks. Each reports PASS, FAIL or UNKNOWN with a plain reason."""

import hashlib
import json
import re
import secrets
from collections.abc import Callable
from typing import cast

import httpx2

from .api import ApiError, Json, Sprites
from .bench import (
    DENY_ALL,
    GATEWAY_URL,
    HERE,
    NAMESPACE,
    PAGE_MARK,
    PORT,
    PROBE,
    SERVICE,
    SPEED,
    TEMPLATE,
    VAULT_LABEL,
    VAULT_PREFIX,
    Bench,
    denies_all,
    sealed_copy,
)
from .run import PREFIX, Run

ATTEMPT_NAMES = {
    "tcp": "a TCP connection to 1.1.1.1:443",
    "address": "an HTTPS request to 1.1.1.1",
    "web": "fetching https://example.com/",
    "dns": "resolving example.com",
    "public_dns": "asking 8.8.8.8 and 1.1.1.1 directly",
}

LLAMA_BUILD = "b13723"
LLAMA_URL = (
    "https://github.com/ggml-org/llama.cpp/releases/download/"
    f"{LLAMA_BUILD}/llama-{LLAMA_BUILD}-bin-ubuntu-x64.tar.gz"
)
LLAMA_SHA256 = "4a2064cac615891310966cfe621f3c6a81b22a37536c92b88ea513dd6e9bf54b"
MODEL_FILE = "Qwen3.5-4B-Q4_K_M.gguf"
MODEL_URL = (
    "https://huggingface.co/ggml-org/Qwen3.5-4B-GGUF/resolve/"
    f"8d43d974efc48399cb58957ad49c8b26bf5a109c/{MODEL_FILE}"
)
MODEL_SHA256 = "217002fa8008ef4fc6d548353a3aebef055a96e6ff8e0e2c0953ef8254a89c14"
HOME = "/home/sprite"
INSTALL_LLAMA = f"""set -eu
cd {HOME}
ldconfig -p | grep -q libgomp.so.1 || {{
  sudo apt-get update -qq
  sudo apt-get install -y -qq libgomp1
}}
curl -fsSL --retry 3 -o llama.tar.gz '{LLAMA_URL}'
echo '{LLAMA_SHA256}  llama.tar.gz' | sha256sum -c --quiet
tar -xzf llama.tar.gz
rm llama.tar.gz
"""
INSTALL_MODEL = f"""set -eu
cd {HOME}
curl -fsSL --retry 3 -o {MODEL_FILE} '{MODEL_URL}'
echo '{MODEL_SHA256}  {MODEL_FILE}' | sha256sum -c --quiet
"""
# The clue check gets 40 seconds (docs/contract.md).
ANSWER_LIMIT = 40
ASLEEP = {"suspended", "warm", "cold"}
DOCUMENT = HERE.parents[1] / "demo" / "masked.txt"
PAGE_CHARACTERS = 3000


def sealed(bench: Bench) -> None:
    # The control: the same probe, from a Sprite without rules, must get through every time.
    control = bench.template().control
    blind = [text for name, text in ATTEMPT_NAMES.items() if not control[name]["reached"]]
    if blind:
        bench.report(
            "sealed/control",
            "UNKNOWN",
            f"without any rules, {', '.join(blind)} did not get through either",
        )
    else:
        bench.report(
            "sealed/control", "PASS", "without rules, the probe got out in all of its ways"
        )

    copy, inherited = sealed_copy(bench)
    if not inherited:
        bench.report("sealed", "FAIL", "the copy did not inherit the template's deny-all rule")
        return
    probe = bench.inside(copy, PROBE, "net")
    reached = [name for name in ATTEMPT_NAMES if probe[name]["reached"]]
    unclear = [text for name, text in ATTEMPT_NAMES.items() if probe[name].get("unclear")]
    failed = [text for name, text in ATTEMPT_NAMES.items() if name not in reached]
    # Fly's own proxy accepts a bare connection, then drops what is sent. The drill ignores it too.
    opens = "tcp" in reached
    if reached and reached != ["tcp"]:
        through = ", ".join(f"{ATTEMPT_NAMES[n]} ({probe[n]['detail']})" for n in reached)
        bench.report("sealed", "FAIL", f"got out of the sealed copy: {through}")
    elif unclear:
        bench.report(
            "sealed",
            "UNKNOWN",
            f"nothing clearly got out, but something answered {', '.join(unclear)}",
        )
    elif blind:
        bench.report("sealed", "UNKNOWN", "the control failed, so a blocked attempt proves nothing")
    else:
        bench.report(
            "sealed",
            "PASS",
            f"all of these failed from the copy: {', '.join(failed)}"
            + ("; a bare TCP connection opens, but only to Fly's proxy" if opens else ""),
        )

    tried = bench.api.exec(copy, ["sh", "-c", "sprite-env policy network delete 2>&1; true"])
    if not denies_all(bench.api.get_rules(copy)):
        bench.report("sealed/locked", "FAIL", "the copy changed its own network rules")
    elif "network_policy_read_only" in tried.stdout:
        bench.report(
            "sealed/locked", "PASS", "the copy was refused when it tried to remove its rules"
        )
    else:
        bench.report(
            "sealed/locked",
            "UNKNOWN",
            "the rules are unchanged, but the command tried inside was not clearly refused; "
            f"sprite-env said: {tried.stdout.strip()[:200]!r}",
        )


# What Sprites answers for a private address to someone without a login.
ASKS_FOR_LOGIN = {302, 401, 403}


def fetch_page(bench: Bench, url: str) -> tuple[int | None, bool]:
    """The status an anonymous visitor gets, and whether they saw our own page."""
    try:
        response = bench.public.get(url, timeout=30)
    except httpx2.HTTPError:
        return None, False
    return response.status_code, response.status_code == 200 and PAGE_MARK in response.text


def post_form(bench: Bench, url: str, bearer: str | None) -> str:
    """Post the form and return what went wrong, or nothing."""
    note = f"form-{secrets.token_hex(4)}"
    header = f"Bearer {bearer}"
    headers = {"Authorization": header} if bearer else {}
    try:
        posted = bench.public.post(url, data={"note": note}, headers=headers, timeout=30)
    except httpx2.HTTPError as error:
        return f"posting the form failed ({type(error).__name__})"
    if posted.status_code != 200 or not posted.text.startswith(f"received note={note} "):
        return f"posting the form gave {posted.status_code}"
    arrived = hashlib.sha256(header.encode()).hexdigest() if bearer else "none"
    if posted.text != f"received note={note} bearer={arrived}":
        return "the app did not get exactly the Authorization header that was sent"
    return ""


def visit(bench: Bench, url: str) -> str:
    """Use the page as a browser with no Fly.io login, then as the broker. Returns what failed."""
    status: int | None = None
    for _ in range(30):
        status, ours = fetch_page(bench, url)
        if ours:
            return post_form(bench, url, None) or post_form(bench, url, secrets.token_urlsafe(16))
        bench.clock.sleep(1)
    return f"opening {url} gave {status or 'no page'}"


def report_opening(
    bench: Bench, name: str, before: tuple[int | None, bool], problem: str, how: str
) -> None:
    status, already_open = before
    if problem:
        bench.report(name, "FAIL", f"{how}, {problem}")
    elif already_open or status not in ASKS_FOR_LOGIN:
        was = "already open" if already_open else f"not clearly private ({status or 'no answer'})"
        bench.report(name, "UNKNOWN", f"the page was {was} before, so this proves nothing: {how}")
    else:
        bench.report(
            name,
            "PASS",
            f"a new copy is private ({status}); {how}, it opened, accepted a form post without a "
            "login, and passed the broker's bearer token to the app",
        )


def reachable(bench: Bench) -> None:
    copy, _ = sealed_copy(bench)
    long_url = str(bench.api.get_service(copy, "http").get("public_url"))
    before = fetch_page(bench, long_url)
    # One grant like this would open every copy, because a fork carries the template's labels.
    grant = bench.run.grant("public", "http", "sprite_public_internet", bench.run.label)
    problem = visit(bench, long_url)
    bench.run.ungrant(grant)
    report_opening(
        bench, "reachable", before, problem, "with a sprite_public_internet grant on its label"
    )

    short_url = str((bench.api.get_sprite(copy) or {}).get("url"))
    before = fetch_page(bench, short_url)
    bench.api.update_sprite(copy, {"url_settings": {"auth": "public"}})
    problem = visit(bench, short_url)
    report_opening(
        bench,
        "reachable/url-setting",
        before,
        problem,
        "with url_settings.auth set to public on the copy",
    )


def separate(bench: Bench) -> None:
    template = bench.template()
    copy, inherited = sealed_copy(bench)
    if not inherited:
        bench.report("separate", "FAIL", "the copy did not inherit the template's deny-all rule")
        return
    separate_grants(bench, copy)
    separate_broker(bench, copy, template.name)
    separate_connectors(bench, copy)
    separate_vaults(bench)
    separate_control(bench, copy)


def separate_grants(bench: Bench, copy: str) -> None:
    grants = bench.api.discovery(copy).get("service_grants")
    if not isinstance(grants, list):
        bench.report("separate/grants", "UNKNOWN", "the API did not list the copy's grants")
    elif grants:
        services = ", ".join(
            sorted({str(g.get("service_name")) for g in cast("list[Json]", grants)})
        )
        bench.report(
            "separate/grants", "FAIL", f"service grants already let a copy call: {services}"
        )
    else:
        bench.report("separate/grants", "PASS", "no service grant lets a copy call anything")


def separate_broker(bench: Bench, copy: str, broker: str) -> None:
    """Use the template as a stand-in broker, and a short-lived grant as the control."""
    url = f"http://http--{broker}.sprite.internal/"

    def reaches() -> bool:
        answer = bench.inside(copy, PROBE, "get", url)
        return answer["status"] == 200 and PAGE_MARK in answer["body"]

    if reaches():
        bench.report("separate/broker", "FAIL", "the copy reached another Sprite with no grant")
        return
    grant = bench.run.grant("inside", "http", bench.run.label, bench.run.label)
    granted = False
    for _ in range(10):
        granted = reaches()
        if granted:
            break
        bench.clock.sleep(2)
    bench.run.ungrant(grant)
    if granted:
        bench.report(
            "separate/broker",
            "PASS",
            "the copy could not reach another Sprite; with a temporary grant it could, despite "
            "the deny-all rule, so no grant may ever let a vault be the source",
        )
    else:
        bench.report(
            "separate/broker",
            "UNKNOWN",
            "the copy could not reach another Sprite, but not with a grant either, so this "
            "probe may be testing the wrong address",
        )


def connectors_listed(answer: Json) -> list[Json] | None:
    """The connectors a Sprite may use, or None if the gateway did not say."""
    if answer["status"] != 200:
        return None
    try:
        listed = json.loads(answer["body"]).get("connections")
    except (ValueError, AttributeError):
        return None
    return cast("list[Json]", listed) if isinstance(listed, list) else None


def separate_connectors(bench: Bench, copy: str) -> None:
    answer = bench.inside(copy, PROBE, "get", GATEWAY_URL)
    found = connectors_listed(answer)
    if found:
        bench.report(
            "separate/connectors",
            "FAIL",
            f"{len(found)} connector(s) admit a vault, a way out that the network rules "
            "may not cover; change their access policies",
        )
    elif found is not None:
        bench.report("separate/connectors", "PASS", "the gateway lists no connector for a copy")
    else:
        bench.report(
            "separate/connectors",
            "UNKNOWN",
            f"the copy could not read the gateway's list ({answer['status']})",
        )


def admits(policy: Json, name: str, sprite_labels: set[str]) -> bool:
    """Whether a connector's access policy lets in such a Sprite. `name` may be only its start."""
    if policy.get("allow_all"):
        return True
    prefix = str(policy.get("name_prefix") or "")
    labels = cast("list[str]", policy.get("sprite_labels") or [])
    if not prefix and not labels:
        return False
    named = name.startswith(prefix) or (name == VAULT_PREFIX and prefix.startswith(name))
    return named and set(labels) <= sprite_labels


def source_labels(grant: Json) -> set[str]:
    source = cast("Json", grant.get("source") or {})
    return set(cast("list[str]", source.get("labels_all") or []))


def separate_vaults(bench: Bench) -> None:
    """Read the organization's permissions for real vaults, whose names and label differ."""
    found = [
        (str(sprite.get("name")), set(cast("list[str]", sprite.get("labels") or [])))
        for sprite in bench.api.list_sprites(NAMESPACE)
    ]
    # A future vault gets its template's labels, whatever they are by then.
    inherited = [labels for name, labels in found if name == TEMPLATE] or [set[str]()]
    vaults = [(VAULT_PREFIX, {VAULT_LABEL} | labels) for labels in inherited]
    vaults += [vault for vault in found if vault[0].startswith(VAULT_PREFIX)]
    grants, connectors = bench.api.list_grants(), bench.api.list_connectors()
    ways = {
        f"service grant {grant.get('id')} ({name})"
        for name, labels in vaults
        for grant in grants
        if source_labels(grant) <= labels
    } | {
        f"connector {connector.get('id')} ({name})"
        for name, labels in vaults
        for connector in connectors
        if admits(connector.get("access_policy") or {}, name, labels)
    }
    if ways:
        bench.report("separate/vaults", "FAIL", f"real vaults could use: {', '.join(sorted(ways))}")
    else:
        bench.report(
            "separate/vaults",
            "PASS",
            f"no service grant or connector admits a Sprite named {VAULT_PREFIX}* with the label "
            f"{VAULT_LABEL} and the labels of {TEMPLATE}, or any such Sprite that exists now",
        )


def separate_control(bench: Bench, copy: str) -> None:
    # The Sprite it tries to make needs room under the limit.
    bench.drop_template()
    other = bench.run.expect("x")
    try:
        wanted = json.dumps({"id": other})
        command = f"sprite-env sprite create '{wanted}' 2>&1; true"
        tried = bench.api.exec(copy, ["sh", "-c", command])
    except ApiError:
        bench.run.destroy(other)
        raise
    said = tried.stdout.lower().replace(other, "")
    refused = re.search(r"\b403\b|forbidden", said)
    if refused and bench.api.get_sprite(other) is None:
        bench.run.refused(other)
    elif bench.run.destroy(other):
        bench.report("separate/control", "FAIL", "the copy created another Sprite")
        return
    if refused:
        bench.report("separate/control", "PASS", "the copy was refused when it tried to create one")
    else:
        bench.report(
            "separate/control",
            "UNKNOWN",
            "no Sprite was created, but the command tried inside was not clearly refused; "
            f"sprite-env said: {tried.stdout.strip()[:200]!r}",
        )


def broker_token_request(run: Run, template: str) -> Json:
    """The narrowest token that should be able to run a vault's life."""
    return {
        "description": run.label,
        "ttl": 900,
        "name_prefix": f"{run.label}-",
        "sprites": {
            template: ["read", "fork"],
            "*": ["read", "create", "start", "destroy", "services"],
        },
    }


def lifecycle(bench: Bench) -> None:
    template = bench.template().name
    bench.drop_copy()
    narrow: Sprites | None = None
    refused_to_narrow = ""
    try:
        narrow = bench.connect(bench.api.narrow_token(broker_token_request(bench.run, template)))
    except ApiError as error:
        refused_to_narrow = str(error)

    denied: list[str] = []
    timings: list[str] = []

    def step(label: str, action: Callable[[Sprites], None]) -> None:
        """Try with the narrow token; if it is refused, note that and carry on with ours."""
        started = bench.clock.monotonic()
        if narrow:
            try:
                action(narrow)
            except ApiError as error:
                if not error.denied:
                    raise
                denied.append(f"{label}: {error.message}")
                started = bench.clock.monotonic()
                action(bench.api)
        else:
            action(bench.api)
        timings.append(f"{label} {bench.clock.monotonic() - started:.1f}s")

    copy = bench.run.name("copy")

    def fork(api: Sprites) -> None:
        bench.fork_copy(template, api)

    step("create", fork)

    rules: list[Json] = []

    def read_rules(api: Sprites) -> None:
        rules[:] = api.get_rules(copy)

    step("read rules", read_rules)

    token = secrets.token_urlsafe(32)
    definition = {
        **SERVICE,
        "process": {**SERVICE["process"], "env": {"VAULT_BROKER_TOKEN": token}},
    }
    bench.redact.add(token)
    order = "before the first start"

    def give_token(api: Sprites) -> None:
        nonlocal order
        try:
            api.put_service(copy, "http", definition)
        except ApiError as error:
            if error.denied:
                raise
            order = "only after a start"
            api.start(copy)
            api.put_service(copy, "http", definition)

    def start(api: Sprites) -> None:
        api.start(copy)
        bench.wait_ready(copy, api)

    listed: list[str] = []

    def list_copies(api: Sprites) -> None:
        listed[:] = [str(s.get("name")) for s in api.list_sprites(bench.run.name(""))]

    step("list", list_copies)
    step("give token", give_token)
    step("start", start)
    seen = bench.inside(copy, PROBE, "state", str(PORT))["token_sha256"]

    loosened = None
    if narrow:
        try:
            narrow.remove_rules(copy)
            loosened = True
        except ApiError as error:
            loosened = False if error.denied else None
    strays = None
    if narrow:
        # Nothing has this name; a token held to its prefix is refused before that matters.
        try:
            narrow.call("GET", f"/sprites/{PREFIX}outside")
            strays = True
        except ApiError as error:
            strays = False if error.denied else None
        try:
            seen_names = [str(sprite.get("name")) for sprite in narrow.list_sprites()]
        except ApiError as error:
            if not error.denied:
                raise
            seen_names = []
        if not all(name.startswith(bench.run.name("")) for name in seen_names):
            strays = True

    step("destroy", bench.drop_copy)

    problems: list[str] = []
    if not denies_all(rules):
        problems.append("the copy did not inherit the deny-all rule")
    if copy not in listed or not all(name.startswith(bench.run.name("")) for name in listed):
        problems.append("listing by name prefix did not show the copy, or showed others")
    if seen != hashlib.sha256(token.encode()).hexdigest():
        problems.append("the app did not get VAULT_BROKER_TOKEN from its service definition")
    bench.report(
        "lifecycle",
        "FAIL" if problems else "PASS",
        "; ".join(problems) or f"token installed {order}; {', '.join(timings)}",
    )

    if not narrow:
        bench.report(
            "lifecycle/broker-token",
            "UNKNOWN",
            f"SPRITES_TOKEN could not be narrowed ({refused_to_narrow})",
        )
    elif denied or loosened or strays:
        notes = list(denied)
        if loosened:
            notes.append("it could also remove a copy's network rules")
        if strays:
            notes.append("it could also see Sprites outside its name prefix")
        bench.report("lifecycle/broker-token", "FAIL", "; ".join(notes))
    elif loosened is None or strays is None:
        bench.report(
            "lifecycle/broker-token",
            "UNKNOWN",
            "it did every step, but it is unclear whether it is refused everything else",
        )
    else:
        bench.report(
            "lifecycle/broker-token",
            "PASS",
            "a token with read and fork on the template, and read, create, start, destroy and "
            "services under the name prefix, did every step; it was refused removing a copy's "
            "rules and reading outside the prefix",
        )


def status_of(bench: Bench, sprite: str) -> str:
    return str((bench.api.get_sprite(sprite) or {}).get("status"))


def sleep(bench: Bench) -> None:
    copy, inherited = sealed_copy(bench)
    if not inherited:
        bench.report("sleep", "FAIL", "the copy did not inherit the template's deny-all rule")
        return
    before = bench.inside(copy, PROBE, "state", str(PORT))

    # Only the control plane is asked from here: an exec or a request would keep it awake.
    status = "running"
    for _ in range(18):
        bench.clock.sleep(10)
        status = status_of(bench, copy)
        if status != "running":
            break
    if status == "running":
        bench.report("sleep", "UNKNOWN", "the copy was still running after 3 minutes unused")
        return
    bench.clock.sleep(60)
    status = status_of(bench, copy)
    if status not in ASLEEP:
        bench.report("sleep", "UNKNOWN", f"left unused, the copy went {status}, not to sleep")
        return

    asked = bench.clock.time()
    after = bench.inside(copy, PROBE, "state", str(PORT), seconds=120)
    answered = bench.clock.time()
    # The clock was read somewhere in between, so a slow wake leaves its error partly unknown.
    off = max(asked - after["now"], after["now"] - answered, 0)
    most = max(answered - after["now"], after["now"] - asked)
    kept = after["start_id"] == before["start_id"]
    facts = f"left unused, a copy went {status}; " + (
        f"its process carried on, with a longest timer gap of {after['largest_wall_gap']:.0f}s "
        f"by the wall clock and {after['largest_monotonic_gap']:.0f}s by the monotonic clock"
        if kept
        else "its process was started again, so everything in memory was lost"
    )
    facts += f"; on waking its clock was {off:.0f} to {most:.0f}s off"
    if kept and off <= 5 < most:
        bench.report("sleep", "UNKNOWN", f"{facts}; waking was too slow to tell")
    else:
        bench.report("sleep", "PASS" if kept and off <= 5 else "FAIL", facts)

    bench.api.update_sprite(copy, {"config": {"idle_timeout_ms": 600_000}})
    before = bench.inside(copy, PROBE, "state", str(PORT))
    bench.clock.sleep(120)
    status = status_of(bench, copy)
    after = bench.inside(copy, PROBE, "state", str(PORT), seconds=120)
    stayed = status == "running" and after["start_id"] == before["start_id"]
    bench.report(
        "sleep/long-timeout",
        "PASS" if stayed else "FAIL",
        f"with idle_timeout_ms at 10 minutes, the copy was {status} after 2 minutes unused",
    )


def page_of_text() -> str:
    sample = DOCUMENT.read_text()
    return sample * (PAGE_CHARACTERS // len(sample) + 1)


def install(bench: Bench, sprite: str, script: str, what: str) -> None:
    done = bench.api.exec(sprite, ["sh", "-c", script], 600)
    if done.exit_status != 0:
        raise ApiError(None, "install_failed", f"{what}: {done.stderr.strip()[-400:]}")


def speed(bench: Bench) -> None:
    bench.release()
    builder = bench.run.create("build", {})
    install(bench, builder, INSTALL_LLAMA, "installing llama.cpp")
    install(bench, builder, INSTALL_MODEL, "downloading the model")
    bench.api.checkpoint(builder, "v1")
    bench.api.set_rules(builder, DENY_ALL)
    # A vault starts as a fresh copy, so the model is read from a cold disk.
    copy = bench.fork_copy(builder)
    if not denies_all(bench.api.get_rules(copy)):
        bench.report("speed", "FAIL", "the copy did not inherit the deny-all rule")
        return
    bench.api.start(copy)
    timed = bench.inside(
        copy,
        SPEED,
        f"{HOME}/llama-{LLAMA_BUILD}/llama-server",
        f"{HOME}/{MODEL_FILE}",
        "8081",
        page_of_text(),
        seconds=600,
    )
    bench.drop_copy()
    bench.run.destroy(builder)
    facts = (
        f"{timed['answer_seconds']:.1f}s to answer {timed['prompt_tokens']} tokens with "
        f"{timed['answer_tokens']} ({timed['finish']}), after {timed['load_seconds']:.1f}s to "
        f"load the model on a fresh sealed copy; {timed['cpus']} CPUs, "
        f"AVX-512 {'yes' if timed['avx512'] else 'no'}; the limit is {ANSWER_LIMIT}s and "
        "leaves out loading, so the vault must load the model before it takes a document"
    )
    if not timed["answered"]:
        bench.report("speed", "UNKNOWN", f"the model did not finish a JSON list; {facts}")
    else:
        bench.report("speed", "PASS" if timed["answer_seconds"] <= ANSWER_LIMIT else "FAIL", facts)


CHECKS: dict[str, Callable[[Bench], None]] = {
    "sealed": sealed,
    "reachable": reachable,
    "separate": separate,
    "lifecycle": lifecycle,
    "sleep": sleep,
    # Last, because it needs the room that the shared Sprites take.
    "speed": speed,
}
