# Contract between broker and vault

The types live in `contracts/`. `tests/test_vault_contract.py` runs these rules against the fake
vault, and must run them against the real one too. A change here needs both developers. `docs/handoff.md` says who builds which part.

## AI tool to broker

Three MCP tools. Each employee connects with their own bearer token, and the broker takes the
employee from that token, never from a tool argument.

An employee ID is a short string such as `employee-1`. One broker setting lists each employee's
ID, password hash and MCP token, so the browser login, the MCP connector, the file lookup and the
vault all use the same ID. Part 4 owns that list.

| Tool | Returns |
| --- | --- |
| `request_document(description, task)` | `session_id` and `approval_url` |
| `get_approved_context(session_id)` | `status`, and `text` once approved. Waits up to 45 seconds. |
| `submit_answer(session_id, answer)` | `status` and `approval_url`, where the employee reads it |

- A session that belongs to someone else looks exactly like one that does not exist.
- `approval_url` is `<broker>/sessions/<session_id>`. It holds nothing secret: opening it needs
  the employee's own browser login, which the AI tool does not have.
- `request_document` fails if there is no single clear match. It does not list file names.
  A description with more than 12 words that a title lacks does not match that title. After ten
  requests in ten minutes that opened no session, it refuses that employee. Failures and
  cancelled requests count, but refusals for having too many open sessions do not.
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
vault then stays empty. Errors never repeat values or field names from the input. Broken JSON
may get `422` before the token is checked. For `/ingest`, a body that does not match
`IngestRequest` gets `422` first, then a vault in the wrong state gets `409`, and only then are the
text and key checked.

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

- The vault compares the clock with its deadline on every read and every change, so an idle or
  sleeping vault still stops on time. It does not rely on a timer.
- `preparing` covers a vault that has no document yet. Text is released only while `approved`.
- `closed`, `rejected`, `expired` and `failed` are final. The vault drops the document, the map
  and the answer at once, and keeps only the counts for `GET /receipt`.
- Slow work checks the status and the clock again before saving its result, in one step. Work that
  finishes after expiry is thrown away.
- The broker calls `GET /receipt` on every open session every few seconds, and `GET /release` only
  if that fails. Ten seconds after it first sees a final status, so the last page can load, it
  saves the receipt, destroys the vault, then removes the session. If the receipt cannot be read,
  it saves the last one it read, if any, and destroys the vault anyway. It also saves the last one
  when a vault has disappeared. Such a receipt can be older than the vault's last state. If
  `GET /release` has since reported an approval, it says so. It ignores any other later status,
  because that does not say what happened before: a restarted vault reports `preparing`. If saving fails just as the vault goes, the receipt is lost.
- Before the broker destroys a vault at the age limit, or because the broker itself is stopping,
  it saves the receipt with the status so far. If the broker crashes, those receipts are lost.
- Start the broker with a short graceful stop, such as Uvicorn's `--timeout-graceful-shutdown 5`.
  Open AI connections can otherwise delay the removal of vaults until the host kills the broker.
  Saving receipts then takes up to 7 seconds before the first vault is destroyed, and destroying
  them up to a minute, so let the host wait 75 seconds. Vaults left over go at the next start.
- Give each running broker its own Fly.io account. At start a broker destroys every vault in its
  account, including one that another broker is using.
- The broker also destroys any vault older than 35 minutes, and any that has no session and is
  not being created. `VaultManager` notes a session ID before it starts creating the vault, and
  keeps the note until the session is stored or creation fails. Sessions are kept in memory, so when the broker
  starts it destroys every vault it finds before it accepts requests.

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
  One `TicketVerifier` lives as long as the vault.
  It pins the algorithm and checks session, employee and expiry. It accepts each `jti` once,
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
- Characters that cannot be seen, or that change the order of the text on screen, are removed from
  the document, the task, the company terms, `text` and the answer. So what the employee reads is
  all there is. If that changes `text`, or leaves it empty, the answer is `422` and the review page
  with the cleaned text, which needs a new approval. Joiners and emoji style characters go too.
- If masking makes the text too long for an approval (10 MB), the session ends as `failed`.
- A wrong status gets `409`. For approve, reject and finish it comes with the page for the current
  status, because the session may have expired just before the click.
- The broker's ticket page needs its own policy, the same as below but with `form-action` set to
  that one vault's origin.

The document, task, answer and findings are all untrusted. Pages show them as escaped plain text,
never as HTML or Markdown. Every vault page is sent with
`Content-Security-Policy: default-src 'none'; style-src 'self'; script-src 'self'; connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'`,
so scripts and styles are files served by the vault. Every response of the vault, and the
broker's login, ticket and receipt pages, has `Cache-Control: no-store`.

**The isolation drill** makes two attempts, each limited to 3 seconds: start an HTTPS connection to
`1.1.1.1` and to `example.com`. The result is `blocked` only if no server answers either. An answer
with a certificate that is not trusted still counts. An open TCP connection alone does not:
Fly.io's own proxy accepts it, then drops what is sent. The Fly.io checks use the same two servers.

## Receipt

The receipt holds the session and employee IDs, status, approval time, drill result and counts,
and nothing else leaves with it. Counts are 0 while `preparing`; hidden values and clues are final
from `in_review` on. Before saving, the broker checks that both IDs match its own session, and
throws the receipt away if they do not.

The broker serves `GET /receipts/<session_id>` to the employee the receipt names, behind the same
login. Anyone else gets the same `404` as for a receipt that does not exist. Receipts are kept in
SQLite, so they outlive the session and a restart. When a session is gone, `/sessions/<session_id>`
redirects there with `303`, but only for the employee the receipt names.

## Review aids

- **Reasons:** each hidden value and finding carries one `Reason`. Model output is mapped to one
  of them, and spans that do not fit the text are dropped.
- **Names:** the vault looks for people and companies that are on no list, with a small model inside
  the vault plus fixed rules, and hides them in this document only. It can miss some. If the model
  is missing, fails or needs more than 60 seconds, the page warns that names were not fully checked.
- **Clues:** the local model flags them, with fixed phrase rules if it fails. The model gets 40
  seconds, so that the whole check ends within 45. The page says which of the two was used.
- **Placeholder warnings:** the answer page marks placeholders the AI was not shown: unknown ones,
  such as `[COMPANY_9]`, and misspelled ones, such as `[Company 1]`. Anything that appears in the
  approved text gets no warning. A valid placeholder used in the wrong place cannot be detected.
- **Side by side:** the answer page shows the original, the approved text and the finished answer.

All of these stay inside the vault. Only the counts in the receipt leave it.

## Placeholders

`[KIND_N]`, matching `PLACEHOLDER_PATTERN`.

- The same value always gets the same placeholder. Each kind counts from 1 in reading order,
  skipping any placeholder already written in the document, which stays ordinary text.
- Secrets become `[SECRET_N]` and are never restored. Where a match overlaps a secret, the secret
  keeps its own placeholder and the rest of the match gets another. Other overlapping matches are
  hidden together, as the kind of the longest one.
- Company terms and hidden values other than secrets ignore upper and lower case, treat any run of
  whitespace as one space, and do not match inside a longer word. This holds for
  masking and for the leak check.
- `BIRTHDATE` covers a date only where the text says it is one of birth: beside a label such as "born"
  or "DOB", or in a table column with that heading. Other dates stay readable.
- Masking and the leak check skip Markdown marks and invisible characters inside names, amounts,
  addresses and phone numbers, so `Acme **Corp**` is found. An underscore in a name counts as
  a space. HTML tags and links are not skipped.
- They also read full-width, bold, circled and small capital letters, and the common Cyrillic and
  Greek look-alikes, as the plain ones. Other look-alikes are not known.
- A number takes the currency right before it, or else the one right after it. If a year, or a
  number in another table cell, took the one after it, the next number is hidden too, because it
  can be the amount just as well.
- `password -> value` counts as a secret only if the value holds a digit or a symbol, because
  arrows are common in code. After `passphrase` any value counts.
- Currency codes that often mean something else, such as `PHP`, count only beside a number that
  looks like money.
- A hidden secret counts as a leak wherever it appears, even inside a longer word. One of three
  characters or fewer counts only as a whole word.
- A restored answer stops growing at 10 million characters. Later placeholders stay as written.
- The secret rules skip placeholders, so `password: [SECRET_1]` is not a leak.
- Only placeholders the AI was shown in the approved text are restored.

## Who owns which files

One part, one branch, one pull request. Parts meet only through `contracts/` and each app's
`interfaces.py`, which change only by agreement. The person merging owns `app.py` in both apps.
The vault's gate takes the other
parts, and a clock, as arguments. Each part keeps its settings in its own class, and its tests in `tests/<app>/<part>/`.

| Part | Files | Provides |
| --- | --- | --- |
| 1 Mask and restore | `vault/src/vault/engine/` | `Engine` |
| 2 Vault API and gate | `vault/src/vault/session/` | Every vault route, state, expiry, cookies and headers |
| 3 Pages | `vault/src/vault/pages/` | `PageRenderer`, and the script and style files. No routes or state |
| 4 Login and tickets | `broker/src/broker/login/`, `vault/src/vault/tickets/` | `/sessions/<id>`, `EmployeeLogin`, `TicketSigner`, `TicketVerifier` |
| 5 MCP connector | `broker/src/broker/mcp/` | The three tools, `SessionStore`, `VaultClient` |
| 6 Vault lifecycle | `broker/src/broker/vaults/` | `VaultManager`, and the watcher that destroys vaults |
| 7 Box | `broker/src/broker/box/` | `DocumentSource` |
| 8 Clue check | `vault/src/vault/clues/` | `ClueFinder`; talks to the model on loopback only |
| 9 Isolation button | `vault/src/vault/drill/` | `IsolationDrill`; part 2 has the route, part 3 the button |
| 10 Receipt page | `broker/src/broker/receipts/` | `ReceiptStore` and `/receipts/<id>` |
| F Fly.io checks | `scripts/fly/` | Proof that a vault is sealed, reachable and fast enough |

Shared packages are already in the lockfile. If a part needs another, ask first.
