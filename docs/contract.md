# Contract between broker and vault

The types live in `contracts/`. `tests/test_vault_contract.py` runs these rules against the fake
vault, and must run them against the real one too. A change here needs both owners.

## Broker to vault

Every call carries `Authorization: Bearer <token>`. The broker makes a new random token for each
vault and installs it as `VAULT_BROKER_TOKEN` when it creates the vault. The vault refuses to
start without it. A missing or wrong token gets `401`.

| Call | Body | Success | Refused with `409` when |
| --- | --- | --- | --- |
| `POST /ingest` | `IngestRequest` | `202` | the vault already took a document |
| `GET /release` | none | `200`, `ReleaseResponse` | never |
| `POST /answer` | `AnswerRequest` | `204` | the status is not `approved` |

A bad body gets `422`, and the error never repeats the input.

## Status

```text
preparing --> in_review --> approved --> answered --> closed
    |             |
    v             +--> rejected
  failed
```

Any state on the top line except `closed` also becomes `expired` 30 minutes after the vault
starts. `closed`, `rejected`, `expired` and `failed` are final: the vault drops the document, the
map and the answer, and the broker destroys it.

`preparing` covers a vault that has no document yet. Text is released only while `approved`.

## Browser to vault

The AI tool only ever gets `<broker>/sessions/<session_id>`. Opening it needs the employee's own
login. The broker checks that the session is theirs, then returns a page that posts a ticket to
the vault. The ticket goes in the body because URLs end up in access logs and browser history.

| Call | Form fields | Result |
| --- | --- | --- |
| `POST /enter` | `ticket` | Sets the session cookie, `303` to `/review` |
| `GET /review` | | The page for the current status |
| `POST /review/approve` | `text`, `csrf` | Runs the leak check on exactly `text`, then `303` to `/review` |
| `POST /review/reject` | `csrf` | `303` to `/review` |
| `POST /review/finish` | `csrf` | Closes an answered session, `303` to `/review` |

- A ticket is a JWT holding `TicketClaims`, signed with Ed25519. The vault pins the algorithm,
  checks session, employee and expiry, and accepts each `jti` once.
- The cookie is `HttpOnly`, `Secure`, `SameSite=Lax` and host-only.
- The broker token does not open browser pages, and the cookie does not open broker calls.
- If the leak check finds anything, the status stays `in_review` and nothing is released.

## Placeholders

`[KIND_N]`, matching `PLACEHOLDER_PATTERN`. The same value always gets the same placeholder, and
each kind counts from 1 in reading order. Text in the document that already looks like a
placeholder must not be restored as if it were one.
Secrets become `[SECRET_N]` and are never restored.

## Who owns which files

One part, one branch, one pull request. Parts meet only through `contracts/` and each app's
`interfaces.py`, which change only by agreement. The person merging owns `app.py` in both apps.
Each part keeps its settings in its own class, and its tests in `tests/<app>/<part>/`.

| Part | Files | Provides |
| --- | --- | --- |
| 1 Mask and restore | `vault/src/vault/engine/` | `Engine` |
| 2 Vault API and gate | `vault/src/vault/session/` | Every vault route, state and expiry |
| 3 Pages | `vault/src/vault/pages/` | Functions that render HTML; no routes or state |
| 4 Login and tickets | `broker/src/broker/login/`, `vault/src/vault/tickets/` | `/sessions/<id>`, signing and checking tickets |
| 5 MCP connector | `broker/src/broker/mcp/` | The three tools, `SessionStore`, the client for vault calls |
| 6 Vault lifecycle | `broker/src/broker/vaults/` | `VaultManager` and cleanup |
| 7 Box | `broker/src/broker/box/` | `DocumentSource` |
| 8 Clue check | `vault/src/vault/clues/` | `ClueFinder`; talks to the model on loopback only |
| 9 Isolation button | `vault/src/vault/drill/` | One route that tries a real outgoing request |
| F Fly.io checks | `scripts/fly/` | Proof that a vault is sealed, reachable and fast enough |

Shared packages are already in the lockfile. If a part needs another, ask first.
