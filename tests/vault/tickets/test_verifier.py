"""The ticket check against every kind of ticket that must not open a vault."""

import base64
import gc
import hashlib
import hmac
import json
import logging
import time
import weakref
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from typing import Any
from uuid import uuid4

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, x25519
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from tests.fakes.broker import FakeBroker

from contracts import IngestRequest
from vault.interfaces import TicketVerifier, TicketVerifierFactory
from vault.tickets import create_ticket_verifier

FACTORY: TicketVerifierFactory = create_ticket_verifier

type Claims = dict[str, Any]


type AnyPrivate = Ed25519PrivateKey | ec.EllipticCurvePrivateKey | x25519.X25519PrivateKey


def public_pem(private: AnyPrivate) -> str:
    public = private.public_key()
    return public.public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode()


class Issuer:
    """Holds the real signing key, and also signs claims that `TicketClaims` would refuse."""

    def __init__(self) -> None:
        self.key = Ed25519PrivateKey.generate()
        self.broker = FakeBroker()
        self.request: IngestRequest = self.broker.ingest_request().model_copy(
            update={"ticket_public_key": public_pem(self.key)}
        )

    def claims(self, **changes: object) -> Claims:
        return self.broker.claims().model_dump(mode="json") | changes

    def sign(self, claims: Claims, **header: Any) -> str:
        return jwt.encode(claims, self.key, algorithm="EdDSA", headers=header)

    def aged(self, seconds: int) -> str:
        """Return a ticket whose 60 seconds started this long ago."""
        claims = self.claims()
        return self.sign(claims | {"iat": claims["iat"] - seconds, "exp": claims["exp"] - seconds})


@pytest.fixture
def issuer() -> Issuer:
    return Issuer()


@pytest.fixture
def verifier(issuer: Issuer) -> TicketVerifier:
    return FACTORY(issuer.request)


def encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode()


def unsigned_part(claims: Claims, **header: object) -> str:
    return ".".join(encode(json.dumps(part).encode()) for part in (header, claims))


def test_accepts_what_the_broker_signs() -> None:
    broker = FakeBroker()

    assert FACTORY(broker.ingest_request()).accept(broker.sign(broker.claims())) is True


def test_accepts_each_ticket_once(issuer: Issuer, verifier: TicketVerifier) -> None:
    first, second = issuer.sign(issuer.claims()), issuer.sign(issuer.claims())

    assert verifier.accept(first) is True
    assert verifier.accept(first) is False
    assert verifier.accept(second) is True


def test_entries_stop_at_a_limit(issuer: Issuer, verifier: TicketVerifier) -> None:
    tickets = [issuer.sign(issuer.claims(jti=str(uuid4()))) for _ in range(201)]

    assert [verifier.accept(ticket) for ticket in tickets] == [True] * 200 + [False]
    # A used ticket must stay used, so nothing is forgotten to make room.
    assert not verifier.accept(tickets[0])


def test_one_id_enters_once_even_in_two_tickets(issuer: Issuer, verifier: TicketVerifier) -> None:
    claims = issuer.claims()

    assert verifier.accept(issuer.sign(claims))
    assert not verifier.accept(issuer.sign(claims | {"exp": claims["exp"] - 1}))


def test_copies_that_arrive_together_enter_once(
    issuer: Issuer, verifier: TicketVerifier, monkeypatch: pytest.MonkeyPatch
) -> None:
    class SlowSet(set[object]):
        """Leaves time for another copy between the check and the change."""

        def __contains__(self, item: object) -> bool:
            found = super().__contains__(item)
            time.sleep(0.01)
            return found

    monkeypatch.setattr(verifier, "_used", SlowSet())
    copies = 8
    together = Barrier(copies)
    ticket = issuer.sign(issuer.claims())

    def accept(_: int) -> bool:
        together.wait()
        return verifier.accept(ticket)

    with ThreadPoolExecutor(copies) as pool:
        assert sum(pool.map(accept, range(copies))) == 1


# The clocks may differ by 5 seconds, and a ticket lives 60. A second or two either side of the
# limit is left out, so that a slow run cannot change the result.
@pytest.mark.parametrize(
    ("age", "accepted"), [(0, True), (62, True), (66, False), (3600, False), (-3, True)]
)
def test_checks_the_time_with_a_few_seconds_to_spare(
    issuer: Issuer, verifier: TicketVerifier, age: int, accepted: bool
) -> None:
    assert verifier.accept(issuer.aged(age)) is accepted


@pytest.mark.parametrize("age", [-10, -3600])
def test_refuses_a_ticket_from_the_future(
    issuer: Issuer, verifier: TicketVerifier, age: int
) -> None:
    assert not verifier.accept(issuer.aged(age))


CHANGES: dict[str, Callable[[Claims], Claims]] = {
    "another session": lambda c: c | {"session_id": str(uuid4())},
    "another employee": lambda c: c | {"employee_id": "employee-2"},
    "lives too long": lambda c: c | {"exp": c["iat"] + 61},
    "lives for years": lambda c: c | {"exp": c["iat"] + 10**9},
    "ends before it starts": lambda c: c | {"exp": c["iat"] - 1},
    "end in milliseconds": lambda c: c | {"exp": c["exp"] * 1000 + 10**9},
    "part of a second": lambda c: c | {"exp": c["exp"] - 0.5},
    "endless": lambda c: c | {"exp": float("inf")},
    "extra claim": lambda c: c | {"admin": True},
    "ID is not a UUID": lambda c: c | {"jti": "1"},
    **{
        f"no {name}": lambda c, name=name: {k: v for k, v in c.items() if k != name}
        for name in ("session_id", "employee_id", "jti", "iat", "exp")
    },
}


@pytest.mark.parametrize("change", CHANGES.values(), ids=CHANGES)
def test_refuses_wrong_claims_with_a_good_signature(
    issuer: Issuer, verifier: TicketVerifier, change: Callable[[Claims], Claims]
) -> None:
    claims = issuer.claims()

    assert not verifier.accept(issuer.sign(change(claims)))
    # The refused ticket must not have used up the ID either.
    assert verifier.accept(issuer.sign(claims))


def test_refuses_another_key(issuer: Issuer, verifier: TicketVerifier) -> None:
    forged = jwt.encode(issuer.claims(), Ed25519PrivateKey.generate(), algorithm="EdDSA")

    assert not verifier.accept(forged)


def test_refuses_a_key_the_ticket_brings_along(issuer: Issuer, verifier: TicketVerifier) -> None:
    key = Ed25519PrivateKey.generate()
    own_key = {"kty": "OKP", "crv": "Ed25519", "x": encode(key.public_key().public_bytes_raw())}
    forged = jwt.encode(issuer.claims(), key, algorithm="EdDSA", headers={"jwk": own_key})

    assert not verifier.accept(forged)


def test_refuses_changed_claims(issuer: Issuer, verifier: TicketVerifier) -> None:
    claims = issuer.claims()
    header, _, signature = issuer.sign(claims).split(".")
    changed = encode(json.dumps(claims | {"jti": str(uuid4())}).encode())

    assert not verifier.accept(f"{header}.{changed}.{signature}")


@pytest.mark.parametrize("name", ["none", "None", "NONE", ""])
def test_refuses_an_unsigned_ticket(issuer: Issuer, verifier: TicketVerifier, name: str) -> None:
    assert not verifier.accept(unsigned_part(issuer.claims(), alg=name, typ="JWT") + ".")


def test_refuses_the_public_key_as_a_shared_secret(
    issuer: Issuer, verifier: TicketVerifier
) -> None:
    # Signed by hand, because PyJWT refuses to use a public key like this.
    body = unsigned_part(issuer.claims(), alg="HS256", typ="JWT")
    secret = issuer.request.ticket_public_key.encode()
    signature = hmac.new(secret, body.encode(), hashlib.sha256).digest()

    assert not verifier.accept(f"{body}.{encode(signature)}")


@pytest.mark.parametrize("name", ["HS256", "ES256", "Ed25519", "none"])
def test_a_good_signature_does_not_excuse_another_algorithm(
    issuer: Issuer, verifier: TicketVerifier, name: str
) -> None:
    body = unsigned_part(issuer.claims(), alg=name, typ="JWT")

    assert not verifier.accept(f"{body}.{encode(issuer.key.sign(body.encode()))}")


@pytest.mark.parametrize(
    "ticket",
    [
        "",
        ".",
        "..",
        "a.b.c",
        "not a ticket",
        "\x00",
        "\ud800",
        "é.é.é",
        "e30.e30.e30",
        f"{encode(b'[]')}.e30.",
        f"{encode(b'[' * 2000)}.e30.",
    ],
)
def test_malformed_tickets_fail_quietly(
    verifier: TicketVerifier, ticket: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)

    assert verifier.accept(ticket) is False
    assert not caplog.records


@pytest.mark.parametrize("body", [b"", b"[]", b"null", b"{", b"\xff", b"[" * 2000])
def test_a_signed_body_that_is_not_claims_fails(
    issuer: Issuer, verifier: TicketVerifier, body: bytes
) -> None:
    ticket = jwt.PyJWS().encode(body, issuer.key, algorithm="EdDSA")

    assert verifier.accept(ticket) is False


def test_refuses_a_ticket_that_is_too_long(issuer: Issuer, verifier: TicketVerifier) -> None:
    claims = issuer.claims()

    assert not verifier.accept(issuer.sign(claims, padding="x" * 4096))
    assert verifier.accept(issuer.sign(claims, padding="x"))


def test_keeps_nothing_of_the_request_but_ids_and_key(issuer: Issuer) -> None:
    request = issuer.request.model_copy(update={"document": b"made-up text", "task": "made-up"})
    gone = weakref.ref(request)
    verifier = FACTORY(request)
    del request
    gc.collect()

    assert gone() is None
    assert not {b"made-up text", "made-up"} & {
        value for value in vars(verifier).values() if isinstance(value, bytes | str)
    }


def private_pem() -> str:
    key = Ed25519PrivateKey.generate()
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


@pytest.mark.parametrize(
    "make_key",
    [
        lambda: "",
        lambda: "fake-key",
        lambda: "\ud800",
        lambda: public_pem(Ed25519PrivateKey.generate()).replace("MCow", "AAAA"),
        lambda: public_pem(ec.generate_private_key(ec.SECP256R1())),
        lambda: public_pem(x25519.X25519PrivateKey.generate()),
        private_pem,
        lambda: encode(Ed25519PrivateKey.generate().public_key().public_bytes_raw()),
    ],
    ids=["empty", "text", "surrogate", "broken", "EC", "X25519", "private", "raw"],
)
def test_refuses_any_other_key_without_repeating_it(
    issuer: Issuer, make_key: Callable[[], str]
) -> None:
    key = make_key()
    request = issuer.request.model_copy(update={"ticket_public_key": key})

    with pytest.raises(ValueError, match=r"^the ticket key is not a PEM Ed25519 public key$"):
        FACTORY(request)
