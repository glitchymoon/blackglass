# Contract between broker and vault

The types live in `contracts/`. `tests/test_vault_contract.py` runs these rules against the fake
vault, and must run them against the real one too. A change here needs both owners.

## AI tool to broker

Three MCP tools. Each employee connects with their own bearer token, and the broker takes the
employee from that token, never from a tool argument.

| Tool | Returns |
| --- | --- |
| `request_document(description, task)` | `session_id` and `approval_url` |
| `get_approved_context(session_id)` | `status`, and `text` once approved. Waits up to 45 seconds. |
| `submit_answer(session_id, answer)` | `status` and `approval_url`, where the employee reads it |

- A session that belongs to someone else looks exactly like one that does not exist.
- `approval_url` is `<broker>/sessions/<session_id>`. It holds nothing secret: opening it needs
  the employee's own browser login, which the AI tool does not have.
- `request_document` fails if there is no single clear match. It does not list file names.
- Once a vault is destroyed its session is gone, and the tools answer as if it never existed.
- No tool ever returns original or restored text, a vault address, a vault token or a ticket.
- For the demo, the connected folder holds only made-up files that every demo employee may read.
  Real files need each employee's own access rights.

## Broker to vault

Every call carries `Authorization: Bearer <token>`. The broker makes a new random token for each
vault and installs it as `VAULT_BROKER_TOKEN` when it creates the vault. The vault refuses to
start without it. A missing or wrong token gets `401`.

| Call | Body | Success | Refused with `409` when |
| --- | --- | --- | --- |
| `POST /ingest` | `IngestRequest` | `202` | the vault took a document already, or has expired |
| `GET /release` | none | `200`, `ReleaseResponse` | never |
| `POST /answer` | `AnswerRequest` | `204` | the status is not `approved` |
| `GET /receipt` | none | `200`, `Receipt` | the vault never took a document |

A bad body gets `422`, as does a document that is not UTF-8 or a key that is not Ed25519. The
vault then stays empty. Errors never repeat values or field names from the input.

## Status

| From | To | When |
| --- | --- | --- |
| `preparing` | `in_review` | masking and the clue check are done |
| `preparing` | `failed` | the document could not be prepared |
| `in_review` | `approved` | the employee approves and the leak check finds nothing |
| `in_review` | `rejected` | the employee rejects |
| `approved` | `answered` | the AI's answer arrives |
| `answered` | `closed` | the employee finishes |
| any of the four above | `expired` | 30 minutes after the vault started |

- `preparing` covers a vault that has no document yet. Text is released only while `approved`.
- `closed`, `rejected`, `expired` and `failed` are final. The vault drops the document, the map
  and the answer at once, and keeps only the counts for `GET /receipt`.
- Slow work checks the status and the clock again before saving its result, in one step. Work that
  finishes after expiry is thrown away.
- The broker calls `GET /release` on every open session every few seconds. Once the status is
  final it saves the receipt, destroys the vault, then removes the session. If the receipt cannot
  be read, it destroys the vault anyway. It also destroys any vault older than 35 minutes, any it has no session
  for, and, since sessions are kept in memory, every vault it finds when it starts.

## Browser to vault

Each vault has its own HTTPS hostname. Opening `/sessions/<session_id>` on the broker needs the
employee's login. The broker checks that the session is theirs, then returns a page that posts a
fresh ticket to the vault. The ticket goes in the body because URLs end up in access logs and
browser history.

| Call | Form fields | Result |
| --- | --- | --- |
| `POST /enter` | `ticket` | Sets the session cookie, `303` to `/review` |
| `GET /review` | | `200`, the page for the current status |
| `POST /review/approve` | `text`, `csrf` | Checks exactly `text`. Clean: `303` to `/review`. Leak: `422` and the review page with the employee's edit and the leaks |
| `POST /review/reject` | `csrf` | `200`, the final page |
| `POST /review/finish` | `csrf` | `200`, the final page |
| `POST /review/drill` | `csrf` | `200`, `DrillResult` as JSON. Allowed in any status that is not final |

- **Ticket:** a JWT whose payload is `TicketClaims.model_dump(mode="json")`, signed with Ed25519.
  The vault pins the algorithm and checks session, employee and expiry. It accepts each `jti` once,
  even if two copies arrive together. A bad ticket gets `403`.
- **`/enter` needs only the ticket.** It comes from another site, so there is no cookie or CSRF
  token yet.
- **Cookie:** `__Host-review`, a new random value for each entry, with `HttpOnly`, `Secure`,
  `SameSite=Lax` and `Path=/`. Every `/review` route needs it, or answers `403`.
- **CSRF token:** random, tied to that cookie, and required on every `POST /review/...`.
- The broker token does not open browser pages, and the cookie does not open broker calls.
- Reject and finish return their page directly, because the vault may be gone before a redirect
  is followed.
- `text` has CRLF line endings turned into LF before it is checked and released.
- A wrong status gets `409`.

The document, task, answer and findings are all untrusted. Pages show them as escaped plain text,
never as HTML or Markdown. Every page is sent with
`Content-Security-Policy: default-src 'none'; style-src 'self'; script-src 'self'; connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'`,
so scripts and styles are files served by the vault. Every response of the vault, and the
broker's ticket page, has `Cache-Control: no-store`.

## Receipt

The broker serves `GET /receipts/<session_id>` to the employee the receipt names, behind the same
login. Anyone else gets the same `404` as for a receipt that does not exist. Receipts are kept in
SQLite, so they outlive the session and a restart. When a session is gone but its receipt exists,
`/sessions/<session_id>` redirects there with `303`.

## Review aids

- **Reasons:** each hidden value carries a fixed phrase saying why it was hidden.
- **Clues:** the local model flags them, with fixed phrase rules if it fails or needs more than 45
  seconds. The page says which of the two was used.
- **Placeholder warnings:** the answer page marks placeholders the AI changed or made up.
- **Side by side:** the answer page shows the original, the approved text and the finished answer.

All of these stay inside the vault. Only the counts in the receipt leave it.

## Placeholders

`[KIND_N]`, matching `PLACEHOLDER_PATTERN`.

- The same value always gets the same placeholder. Each kind counts from 1 in reading order,
  skipping any placeholder already written in the document, which stays ordinary text.
- Secrets become `[SECRET_N]` and are never restored. Where matches overlap, a secret wins over
  anything else; otherwise the longer match wins.
- Names, terms and the leak check ignore upper and lower case, treat any run of whitespace as one
  space, and do not match inside a longer word.
- Only placeholders the AI was shown in the approved text are restored.

## Who owns which files

One part, one branch, one pull request. Parts meet only through `contracts/` and each app's
`interfaces.py`, which change only by agreement. The person merging owns `app.py` in both apps.
Each part keeps its settings in its own class, and its tests in `tests/<app>/<part>/`.

| Part | Files | Provides |
| --- | --- | --- |
| 1 Mask and restore | `vault/src/vault/engine/` | `Engine` |
| 2 Vault API and gate | `vault/src/vault/session/` | Every vault route, state, expiry, cookies and headers |
| 3 Pages | `vault/src/vault/pages/` | `PageRenderer`, and the script and style files. No routes or state |
| 4 Login and tickets | `broker/src/broker/login/`, `vault/src/vault/tickets/` | `/sessions/<id>`, `EmployeeLogin`, `TicketSigner`, `TicketVerifier` |
| 5 MCP connector | `broker/src/broker/mcp/` | The three tools and their login, `SessionStore`, `VaultClient` |
| 6 Vault lifecycle | `broker/src/broker/vaults/` | `VaultManager`, and the watcher that destroys vaults |
| 7 Box | `broker/src/broker/box/` | `DocumentSource` |
| 8 Clue check | `vault/src/vault/clues/` | `ClueFinder`; talks to the model on loopback only |
| 9 Isolation button | `vault/src/vault/drill/` | `IsolationDrill`; part 2 has the route, part 3 the button |
| 10 Receipt page | `broker/src/broker/receipts/` | `ReceiptStore` and `/receipts/<id>` |
| F Fly.io checks | `scripts/fly/` | Proof that a vault is sealed, reachable and fast enough |

Shared packages are already in the lockfile. If a part needs another, ask first.
